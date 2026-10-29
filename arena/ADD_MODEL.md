# 新模型评测入口

`add_model.py` 将已部署的 OpenAI 兼容模型服务接入现有 Arena。它依次执行完整工具调用
冒烟、轨迹生成、首次运行选择、增量对战、全榜 BT 拟合、全部现有详细指标、HTML 榜单和
新模型自动评测报告。既有榜单是只读基线，每次接入生成独立版本。

## 配置

以 `new_model.example.json` 为模板创建本地配置，填写模型显示名称、服务的请求 model ID、
实际支持的上下文长度，以及端点和凭证的环境变量名。不要在 JSON 中填写凭证值。
路径相对于配置文件；`eval_python` 相对路径也相对于配置文件。

### 普通参赛模型：仅入榜，不生成专题报告

模型可以从各自独立的轨迹目录逐个接入，不需要合并或搬动原始文件。在完整配置的顶层
加入以下字段（下例是配置片段，不是独立配置）：

```json
{
  "mark_as_new": false,
  "generate_report": false,
  "trajectory_dir": "../sandbox-image/results/model_x_batch/ModelX"
}
```

`model.name` 填榜单显示名称，`model.model_id` 必须匹配原始轨迹中的请求模型 ID。
`trajectory_dir` 相对于配置文件，直接指向包含原始轨迹及对应 `.run.log` 的目录。
轨迹的校验和首次 300 秒选取规则与其他接入方式相同；已有完整冒烟和网络探针记录仍需保留。

两个开关均只接受布尔值，默认均为 `true`，保留原有接入行为：

- `mark_as_new: false`：以普通参赛模型展示，总榜、分赛道与能力卡片不显示“新”标签；
  接入模型名称、运行条件和增量调度仍保存在元数据中。
- `generate_report: false`：不执行独立专题报告，不调用报告分析模型，也不要求其服务或
  凭证；可省略 `report_analysis`。报告阶段记录为 `skipped`，榜单不显示报告入口。
  对战与详细指标仍会调用 judge，需要原有 judge 配置及凭证。

普通参赛模型仍参加胜负矩阵、全池 BT 拟合、运行体检、纠正落实、命令恢复、工具幻觉、
败因统计及全榜基准。保留 `classification_tasks`（以及可选的 `classification_taxonomy`），
即可同时更新分赛道排行、代表模型和能力卡片。这些内容不依赖独立专题报告。
两个开关也可独立使用；普通模型单独生成报告时同样不显示“新模型”标签。

预览和正式执行沿用相同入口，为每个模型使用独立的完整配置和新的输出目录：

```bash
.venv/bin/python arena/add_model.py \
  --spec arena/model_x.local.json --out arena/out/model_x_v1 --dry-run

.venv/bin/python arena/add_model.py \
  --spec arena/model_x.local.json --out arena/out/model_x_v1 --run
```

该模式完整运行到 `html` 后正常完成，无需 `--stop-after html`。
`--stop-after report` 在禁用报告时会报配置错误；其他停止阶段和离线续跑仍可使用。
自定义本地配置也不要提交凭证；`.local.json` 文件不是全部自动忽略的，按需加入本地
Git 排除规则，或放进已忽略的本地目录。

每次完成榜单页面后，输出目录会保存独立的 `baseline_spec.json`，包含榜单、合并对战池、
轨迹清单、指标缓存和分类数据的引用，不要求存在专题报告。下一个模型的完整配置将
`baseline_report_spec` 指向这份文件，就会与此前全部参赛模型对战：

```json
{
  "baseline_report_spec": "out/model_x_v1/baseline_spec.json"
}
```

继续保留其余公共配置和分类字段，并改成下一个模型的 `model`、`trajectory_dir` 及输出目录。
旧对战和通过校验的旧指标缓存会复用，全榜评分、汇总分母和败因基准重新计算。
若原配置指定了独立 `loss_reason_cache_dir`，其对战池必须匹配新的基线；前一版完整指标
已包含这些判定时可删除该字段，改由新基线的 `metrics/` 缓存复用。
起始基线决定是否包含 MiniCPM，开关不增删已有参赛模型。

已有完成版本保持原样；添加这些配置或升级入口代码后，使用新的输出目录。

### 二级赛道与能力卡片

这些部分由共享页面模板生成，不是对某一份导出 HTML 的手工修改。
新接入配置可添加 `classification_tasks`，使 HTML 榜单和自动报告都包含分维度榜单、
分赛道代表模型及模型能力卡片。示例配置已设置当前确认的分类目录：

```json
{
  "classification_tasks": "../data/14_final/task_classification_review_20261014/confirmed_r3/tasks_137.jsonl"
}
```

默认使用分类文件旁的 `taxonomy.json`；可用 `classification_taxonomy` 指定其他路径，
但不能只配置分类表而不配置题目。原始任务目录仍从基线读取，供轨迹、rubric 和评判使用；
分类文件只提供展示维度。入口核验除 `classification`、`classification_version` 之外的
任务字段完全一致，且分类覆盖全部纳入评测的题目。分类文件、分类表、确认来源与共享
维度代码都纳入版本指纹。未配置分类目录时，继续导出原有页面内容。

模型能力卡片固定采用全部已计分对战（含超时失败分流）、排除平局胜率：高于 50% 是
优势赛道，低于或等于 50% 是待提升赛道。若有 K 个待提升赛道，默认展示最高的 K 个
优势，其余可展开；无待提升时默认展示前 5 个优势。无有效胜负的分类不进入这两组。
综合名次、Arena 评分、置信区间、可能名次范围和对战场次沿用现有总榜数据。

给旧配置添加分类目录或更新入口代码后，遵守原有签名校验，使用新的接入输出目录。
**不要为了更新页面重新运行已经完成的评判。** 已完成版本可使用
`export_html.py --tasks <原始题目> --classification-tasks <分类题目>` 离线导出独立展示版；
报告使用 [MODEL_REPORT.md](MODEL_REPORT.md#task-dimension-rankings-and-interpretation) 中的
独立分类报告入口，省略 `--run-analysis` 即可只复用缓存。当前已完成 MiniCPM 本地
配置及原始接入输出不被改写。

自动报告配置二级分类后，会先完成赛道分析，再将其与案例和指标证据一同用于综合
解读。核心结论开头给出整体概括，赛道观察融入现有结论，不恢复单独的维度文字章节。
旧缓存可复用匹配的案例；新增赛道分析及依赖它的综合解读需使用 `--run-analysis` 补齐。
总入口使用 `--run` 补齐缺失分析，`--offline` 只复用缓存；独立报告入口仍使用
`--run-analysis`。分类报告的综合解读使用独立 `summary_analysis_cache`，默认输出上限
16384；案例与赛道分析默认 8192。未配置分类的报告保留原缓存和输出上限流程。

### 独立报告分析模型

`report` 阶段调用新版 `export_category_report.py`，不再沿用 judge 的模型或配置。
它按已有败因类别匹配不同对战，当前分类表最多生成 16 个案例；没有有效候选的类别会
说明缺失，不强行凑满。旧配置的 `case_limit` 不再限制案例数，预览会显示分类选例策略。
案例完成后，配置了二级分类的报告依次进行赛道能力分析、综合分析；没有二级分类则
直接进行综合分析。每一步的逐字引用验证通过后，才进入依赖它的下一步。

顶层可选 `report_analysis` 控制报告文字生成；省略时使用以下默认值：

```json
{
  "report_analysis": {
    "model": "claude-opus-5-5",
    "endpoint": "https://llm-center.modelbest.co/v1/messages",
    "api_key_env": "ARENA_JUDGE_API_KEY",
    "workers": 2,
    "max_tokens": 8192,
    "summary_max_tokens": 16384,
    "timeout": 600,
    "max_retries": 2,
    "max_input_chars": 180000
  }
}
```

`endpoint` 必须是不含凭证和查询参数的 HTTPS Messages URL；仅接受配置项，不接受
`api_key` 等凭证值字段。`api_key_env` 只填写凭证的环境变量名称，示例复用 judge 的
`ARENA_JUDGE_API_KEY`，不会因此复用 judge 模型。凭证仍由顶层 `env_files` 加载，已有
环境变量优先；预览和离线导出不要求凭证。`report_analysis.workers` 独立于对战和指标
使用的顶层 `workers`。`summary_max_tokens` 用于带赛道分析的综合分析，其余分析使用
`max_tokens`；超出 `max_input_chars` 会报错，不静默截断证据。

`baseline_report_spec` 的 `behavior_metrics` 提供已有行为指标缓存；独立计算的 16 类败因
通过顶层 `loss_reason_cache_dir` 接入。当前示例和 MiniCPM 本地配置已经指向：

```json
{
  "loss_reason_cache_dir": "out/direct7_first300_20260928/loss_reasons_16_approved_v1"
}
```

该目录需保留分类器生成的 `plan.json`、`signature.json`、`requests.jsonl` 和
`judgments.jsonl`，以及 plan 引用的原始理由文件。入口核验分类表、prompt、judge、
端点指纹、原榜对战池、双方轨迹及理由来源；按相同对战和完整请求匹配分类作业，
不依赖两套脚本不同的作业 ID。只导入通过结果验证的成功记录；缺失或失败的记录仍需补判。

示例指定当前七模型报告输入及其详细指标配置。首次预览会读取实际基线数据，检查题集、
rubric、纠正标签、judge、prompt、BT 设置、运行文件和日志哈希、镜像摘要及 OpenCode 版本。
任务数和模型数从这些输入解析，不依赖文档中的历史数字。

在忽略的 env 文件中设置 `NEW_MODEL_BASE_URL`、`NEW_MODEL_API_KEY`、E2B 云凭证与 judge
端点和凭证。`env_files` 按顺序加载，已有环境变量优先。直连时参赛模型凭证会进入沙箱；
relay 时上游凭证保留在宿主机。judge 和云管理凭证不作为模型配置注入。

`connection_mode` 支持 `direct` 和 `relay`。`clear_proxy: true` 仅清除生成子进程的代理，
不影响宿主机 judge。镜像自动固定为基线摘要；任何显式不同的镜像会被拒绝。
`runtime` 仅接受文档示例中的 E2B 设置以及 `EVAL_IMAGE`、`E2B_TEMPLATE`、`AGS_TEMPLATE`、
`REQUIRE_NETWORK_ISOLATION`、`ALLOW_INTERNET`。严格隔离使用 `REQUIRE_NETWORK_ISOLATION: "1"`，
网络探针失败会阻止生成。保留 preflight 日志及隔离探针结果。

## 运行

从仓库根目录使用包含现有 Arena 和 e2b 依赖的解释器：

```bash
.venv/bin/python arena/add_model.py \
  --spec arena/new_model.example.json \
  --out arena/out/new_model_trial --dry-run
```

默认也是预览：不读取 env 文件中的凭证、不创建沙箱、不发请求、不写产物。预览会显示
旧对战数和新增对战上限。只有新模型对现有每个模型的每道题需要新增对战。

填好本地配置后，全流程执行及续跑使用同一命令：

```bash
.venv/bin/python arena/add_model.py \
  --spec arena/new_model.local.json \
  --out arena/out/new_model_v1 --run
```

`--stop-after generation|selection|battles|leaderboard|metrics|html|report` 可停在指定阶段，
便于先审阅冒烟和少量阶段产物。它不表示剩余流程已经完成。
`--offline` 只使用既有轨迹和成功缓存，遇到缺失请求返回待完成状态。
已有外部生成的轨迹可通过配置 `trajectory_dir` 接入；必须含原始非重试 JSON 和对应
`.run.log`，记录要包含已应用的脱敏、模型 ID、镜像及 OpenCode 版本。该模式跳过生成，
应自行保留原有完整冒烟与网络验证记录。

`trajectory_dir` 应指向直接包含这些原始文件的模型目录，而不是批次根目录。
例如已生成的 MiniCPM 批次可在本地配置中设置：

```json
{
  "trajectory_dir": "../sandbox-image/results/data14_minicpm5_job1195199_direct137_20261012_120316/MiniCPM5-0913-step32000-deepthink"
}
```

该字段添加到完整配置的顶层。此批次的 `model.name` 为
`MiniCPM5-0913-step32000-deepthink`，服务请求 `model.model_id` 为 `default`。
接入已有轨迹时不需要模型服务、模型凭证或 E2B 凭证；保留环境变量名称字段即可。
可先用 `--offline --stop-after selection` 验证轨迹，再用同一输出目录加 `--run`
继续对战、榜单、指标和报告阶段。对战与指标需要 judge 端点和凭证；报告需要独立的
`report_analysis` 配置和对应凭证，可以使用同一个凭证环境变量。

## 查看进度

在另一个终端运行只读监控，不需要中断正在执行的入口：

```bash
.venv/bin/python arena/admission_progress.py \
  --out arena/out/new_model_v1 --watch --interval 10
```

`--out` 与生成榜单时的目录保持一致。默认每 10 秒刷新；去掉 `--watch` 只查看一次，
`--json` 输出结构化快照。Ctrl+C 只退出监控，不停止榜单生成。

监控显示各阶段状态、新增对战组合完成数、各对手进度、judge / 规则自动判定 / 跳过及
失败待补判数量。剩余时间按最近成功 judge 结果的文件落盘速度估算，只涵盖对战阶段；
不包含后续详细指标和报告。样本不足、暂停续跑或近期没有新结果时不提供估算。
现有对战按提交顺序保存，早期慢请求可能导致已完成请求暂未落盘，计数会随后批量增加。

详细指标显示成功判定和导入旧缓存的数量；首次运行的完整任务计划在判定结束后才写出，
在此之前不显示总任务数及百分比。报告阶段显示案例分析和综合分析进度。
工具不发请求、不修改评测输出或输入签名，旧版本正在运行时也可直接使用。

## 口径及续跑

- 主榜固定取第一次非重试、日志确认每轮 300 秒的终态运行。首次超时的 600 秒自动重试
  只进入恢复指标，不能替换主榜。生成器发布的最终成功副本不用于主榜选择。
- 旧模型对战全部复用。新增对战固定按对手和 task ID 排序，每个对手的 A/B 位置交替。
  这是独立记录的增量调度策略；与旧榜自适应调度的采样方式不同，不代表统计显著性不变。
- 超时沿用既有失败分流；基础设施错误和其他未归因失败保留为跳过，诊断仍覆盖所有首轮结果。
  judge 调用失败会待补判，不会误认为成功结束，也不新增随机重复对战。
- 新模型加入后全池重新拟合 BT，旧模型的分数及名次可能改变。旧榜的值不直接拼接到新榜。
  原有挂牌条件和 provisional 状态继续保留，完成流程不等于满足挂牌条件。
  默认在本次新增模型名称右侧显示紫色“新”标记；`mark_as_new: false` 可关闭，旧模型不标记。该设置保存在接入元数据中，
  重新导出或刷新指标后仍保留，不修改模型名称和评分。
- 详细指标包括四类终止错误、600 秒恢复、固定纠正集合的落实率、命令恢复和中位重试数、
  不存在工具的调用率、配置指定的败因类别及整体基准倍率，并保留样本覆盖和不可评估项。
  `postprocess_spec` 的 `reason_taxonomy` 会传递到指标与报告，当前配置使用 16 类败因；
  未指定分类表时沿用旧七类。分类表与对应 prompt 也纳入输入哈希，变更需新输出目录。
  旧行为指标逐类检查 prompt、judge、端点指纹、标签版本和原始证据；升级败因分类不会
  阻止复用未变化的纠正、命令恢复和工具幻觉判定。旧七类败因不会转换成十六类。
  独立十六类分类缓存按上述配置导入，双方轨迹、完整理由、败方及请求哈希均需一致。
  全榜分母、中位数及败因基准仍重新汇总。独立的候选败因发现/分类体系研究未被当成新榜指标。
- 自动报告复用既有胜负与指标，只生成分类案例解释、可选的赛道能力分析和综合分析；
  引用需通过逐字证据检查，配置和中文 prompt 均纳入输入指纹。
  指标未完成时不会生成标记为完整的报告，报告分析失败可续跑。
- 当前历史榜记录了端点输入上限尚未统一核验的限制。入口要求新模型支持现有 harness
  上下文长度，但不能补证历史配置缺失的信息。低于现有上下文长度的模型需要新建统一条件
  的比较实验。旧榜非冻结 prompt 不会被新入口自动认定为已冻结。

每个输出目录持有独占锁。`pipeline.json` 保存输入/代码哈希、阶段状态及已完成产物哈希；
配置或输入变化要求新目录。`pipeline_events.jsonl` 追加阶段完成记录。成功对战和有效指标/
报告结果续跑时复用，失败尝试保留。生成阶段不自动追加整题重跑。
指标缓存导入只追加记录，可以补齐部分导入后中断的作业，不覆盖已保存的尝试。
`metrics/cache_imports.json` 记录来源、各指标可复用数量及本次追加数量。
模型、judge 和报告分析端点用独立指纹绑定到同一输出目录；服务 URL 改变需要新版本，
凭证轮换不改变评测版本。
添加缓存来源或升级入口代码后，使用新的输出目录；原目录的输入哈希校验仍然生效。

```text
<out>/
  pipeline.json / pipeline_events.jsonl
  trajectories/.generation/attempts/     原始运行、日志、附件与快照
  run_manifest.json                      固定首次运行及重试
  incremental/                           调度、覆盖、raw/full/slim 归档、成功缓存
  battles.jsonl                          旧对战 + 新对战的完整计分池
  diagnostics.json
  leaderboard/leaderboard.{json,csv,md,html}
  baseline_spec.json                      下次接入可用的基线引用，无需专题报告
  metrics/plan.json / judgments.jsonl / behavior_metrics.json
  model_report_spec.json                  仅启用报告时，传给分类报告的输入配置
  model_report/report.{html,json,sources.json}
  model_report/category_report_spec.json / category_case_plan.json
  model_report/analysis_cache/            分类案例分析；无赛道分类时也保存综合分析
  model_report/track_analysis_cache/      配置二级分类时的赛道能力分析
  model_report/summary_analysis_cache/    配置二级分类时的综合分析
```

退出码：`0` 完成（或完成指定停止阶段）；`2` 配置/验证/执行错误；`3` 请求或证据待补齐；
`130` 生成阶段被中断。输出都位于忽略的评测产物目录，不覆盖基线。

## 验证

```bash
.venv/bin/python -m unittest discover -s arena/tests -v
.venv/bin/python -m unittest discover -s sandbox-image -p 'test_opencode_runtime_config.py' -v
.venv/bin/python -m unittest discover -s sandbox-image -p 'test_run_task_eval_redaction.py' -v
```

离线测试覆盖固定首次运行、失败分流、增量对战去重、缓存续跑、输入漂移、完整指标与报告
阶段的连接。离线验证不等于通过真实 e2b 或模型服务的集成验证。
