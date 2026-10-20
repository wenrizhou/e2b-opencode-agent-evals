# 新增功能与文件导航

整理日期：2026-10-19。本文解释当前工作区的文件职责，不调整评测口径，不迁移或删除文件。

整理前，Git 显示 **75 个新增未跟踪文件、21 个已跟踪修改文件，共 96 个**。
这是相对当前 Git 版本的工作区快照，不表示这些文件均由同一次操作创建，也不等于都已上线。
本次整理另新增本文，并在 `arena/README.md` 添加入口链接。
忽略的本地配置、密钥、题集、轨迹、缓存和导出结果不在这个计数中。

## 1. 日常主要看哪些文件

| 需求 | 文件 | 使用方式 |
| --- | --- | --- |
| 接入新模型，执行到最新版报告 | [add_model.py](add_model.py) | 主入口；先预览，再执行；支持按阶段停止和续跑 |
| 配置新模型、基线和独立报告模型 | [new_model.example.json](new_model.example.json) | 配置模板；实际本地配置使用被忽略的 `new_model.local.json` |
| 查看执行进度 | [admission_progress.py](admission_progress.py) | 只读监控轨迹、对战、指标及报告阶段 |
| 已有榜单，只重新生成网页 | [export_html.py](export_html.py) | 不重新判胜负，不重新拟合 BT |
| 已有榜单和指标，单独生成新版报告 | [export_category_report.py](export_category_report.py) | 已完成旧批次的推荐入口；可单独复用缓存、补写分析 |
| 启动外部可访问的榜单和报告 | [leaderboard_server.py](../trajectory_viewer/leaderboard_server.py) | 显式指定两份 HTML 和监听端口；不计算榜单或报告 |

操作说明主要看 [ADD_MODEL.md](ADD_MODEL.md)；报告细节看 [MODEL_REPORT.md](MODEL_REPORT.md)；
网页和赛道统计口径看 [HTML_REPORT.md](HTML_REPORT.md)。无需逐个运行内部模块。

## 2. 现在的主流程如何连接

```text
new_model.local.json
  model                 被测模型服务配置
  config                对战与指标 judge 配置
  report_analysis       报告强模型配置，默认 claude-opus-5-5
  classification_tasks  独立的二级分类题目目录
          |
          v
add_model.py
  generation   -> gen_trajectories.py -> sandbox-image/run_task_eval.py
  selection    -> build_diagnostics.py 中的首次运行选择
  battles      -> 总入口安排增量对战，复用 run_arena.py 等已有能力
  leaderboard  -> build_leaderboard.py + build_diagnostics.py
  metrics      -> postprocess_leaderboard.py + 旧结果缓存导入
  html         -> export_html.py + report_template.html + dimension_section.html
  report       -> export_category_report.py
                    -> 按败因匹配不同对战案例
                    -> category_report_writer.py 调用独立强模型
                    -> 案例分析
                    -> track_report_analysis.py 赛道分析（配置二级分类时）
                    -> 综合分析
                    -> model_report_template.html + dimension_section.html

leaderboard_server.py -> 发布已经生成的榜单 HTML 和报告 HTML
```

三种模型角色分开：被测模型执行任务；judge 判胜负和详细指标；报告模型解释已有证据。
报告模型可以复用 judge 的凭证变量，但不因此复用 judge 模型。
赛道代表模型、能力卡片和胜率由程序计算，不是报告模型评出来的。

## 3. 新增的主线代码和配置

### 接入、模型体检与正式败因统计

| 文件 | 职责 | 是否需要单独运行 |
| --- | --- | --- |
| [add_model.py](add_model.py) | 全流程编排、旧缓存校验导入、阶段状态与输入/产物指纹 | 日常主入口 |
| [admission_progress.py](admission_progress.py) | 只读进度、对战剩余时间估算、案例/赛道/综合分析进度 | 需要查看进度时 |
| [new_model.example.json](new_model.example.json) | 新模型与独立强模型配置模板 | 编辑配置，不执行 |
| [build_diagnostics.py](build_diagnostics.py) | 选择首次 300 秒运行，单列重试，计算运行错误与恢复等客观指标 | 总入口调用；支持独立历史重建 |
| [diagnostics_direct7.json](diagnostics_direct7.json) | 历史七模型的指定运行目录、排除范围和诊断政策 | 历史基线配置 |
| [reason_taxonomy_v2.json](reason_taxonomy_v2.json) | 已确认的 16 类败因定义、边界和版本 | 正式分类表，不是结果文件 |
| [classify_loss_reasons.py](classify_loss_reasons.py) | 按固定分类表独立分类已有裁判理由、保存可复用缓存 | 单独补算历史败因时；总入口指标阶段不要求先运行它 |

旧七模型的其他指标和独立 16 类败因缓存均可校验后复用；新模型、缺失项和失败项继续判定。
加入新模型后，BT、全榜指标汇总及败因基准仍会重新计算。

### 分赛道榜单与能力展示

| 文件 | 职责 |
| --- | --- |
| [dimension_leaderboard.py](dimension_leaderboard.py) | 验证二级分类副本；按赛道统计各模型胜负、胜率、名次与覆盖 |
| [dimension_section.html](dimension_section.html) | 榜单与报告共用的赛道排行、代表模型、模型能力卡片和交互样式 |

这些是生成模板中的功能，重新导出仍会保留，不是只修改了某一份 HTML。
详细赛道榜默认仅 LLM 裁判；代表模型与能力卡采用全部已计分对战，包含超时失败分流。

### 新版报告及其依赖

| 文件 | 职责 | 当前定位 |
| --- | --- | --- |
| [export_category_report.py](export_category_report.py) | 每种可覆盖败因匹配一个不同对战，准备双方证据、组织新版报告 | 当前报告入口，已接入总入口 |
| [category_report_writer.py](category_report_writer.py) | Anthropic Messages 请求、独立强模型、引用验证后的阶段推进与缓存 | 当前报告内部模块 |
| [track_report_analysis.py](track_report_analysis.py) | 准备赛道统计证据、优势/待提升分组，校验赛道分析引用 | 当前赛道分析模块 |
| [export_model_report.py](export_model_report.py) | 读取与校验报告输入、构建案例证据和报告数据、渲染 HTML | 旧版 CLI 保留；新版仍复用其底层函数 |
| [model_report_automation.py](model_report_automation.py) | 通用分析作业、引用校验、缓存、综合证据；也保留旧选题逻辑 | 新旧报告共用的内部模块 |
| [model_report_template.html](model_report_template.html) | 评测报告的页面结构、统计表、案例和证据展示 | 当前报告模板 |
| [model_report_gemma26.json](model_report_gemma26.json) | 原七模型 Gemma 专题示例及历史数据路径 | 当前接入示例还用它定位基线；不是新模型服务配置 |

不要因为文件名包含旧入口就删除 `export_model_report.py` 或 `model_report_automation.py`。
当前新版流程已不使用旧的“默认 7 个案例”策略；`case_limit` 不限制新版按类别选择的案例数。

## 4. Prompt 文件分哪几类

以下 12 个 prompt 是整理前 Git 显示、清理后保留的新增文件；既有的对战、纠正落实、命令恢复、工具幻觉
prompt 仍继续使用，但没有出现在本次新增文件清单中。

| 文件 | 用途与状态 |
| --- | --- |
| [prompts/judge_loss_reasons_v2.md](prompts/judge_loss_reasons_v2.md) | 正式 16 类败因分类；用于固定分类统计 |
| [prompts/zh/model_report_case_v1.md](prompts/zh/model_report_case_v1.md) | 当前中文版案例分析 |
| [prompts/zh/model_report_track_v1.md](prompts/zh/model_report_track_v1.md) | 当前中文版赛道能力分析，结果交给综合分析 |
| [prompts/zh/model_report_summary_v1.md](prompts/zh/model_report_summary_v1.md) | 当前中文版综合分析，融合指标、案例和赛道分析 |
| [prompts/model_report_case_v1.md](prompts/model_report_case_v1.md) | 旧版英文案例 prompt；保留兼容，不是当前总入口使用的 prompt |
| [prompts/model_report_summary_v1.md](prompts/model_report_summary_v1.md) | 旧版英文综合 prompt；保留兼容 |
| [prompts/reason_discovery_v1.md](prompts/reason_discovery_v1.md) | 败因研究：从原理由发现候选标签 |
| [prompts/reason_merge_v1.md](prompts/reason_merge_v1.md) | 败因研究：批量合并同义标签 |
| [prompts/reason_merge_ids_v1.md](prompts/reason_merge_ids_v1.md) | 败因研究：按标签 ID 生成合并映射 |
| [prompts/reason_global_merge_v1.md](prompts/reason_global_merge_v1.md) | 败因研究：跨批次合并 |
| [prompts/reason_merge_review_v1.md](prompts/reason_merge_review_v1.md) | 败因研究：复核合并关系 |
| [prompts/reason_report_taxonomy_v1.md](prompts/reason_report_taxonomy_v1.md) | 败因研究：提出报告层面的候选分类体系 |

修改正式 prompt 会改变请求指纹；不能把不匹配的旧缓存直接当成新 prompt 的结果。

## 5. 不属于日常新模型主流程的新增工具

### 败因体系研究与独立导出

| 文件 | 用途 |
| --- | --- |
| [extract_valid_judge_reasons.py](extract_valid_judge_reasons.py) | 筛出与所选运行匹配、有明确胜负的有效原裁判理由 |
| [discover_judge_reasons.py](discover_judge_reasons.py) | 开放式提取候选败因，不等同于用正式 16 类分类 |
| [merge_reason_labels.py](merge_reason_labels.py) | 合并候选标签、跨批次对齐与复核 |
| [summarize_reason_taxonomy.py](summarize_reason_taxonomy.py) | 根据候选标签提出分类体系并检查覆盖 |
| [revise_reason_taxonomy.py](revise_reason_taxonomy.py) | 根据离线审阅决策重建分类修订结果与一致性检查 |
| [export_reason_distribution.py](export_reason_distribution.py) | 从已有分类指标导出跨模型败因分布 HTML/CSV/Markdown |

这些工具用于研究、历史补算或独立查看。日常加入新模型不必重新运行“发现、合并、修订分类体系”。
固定的正式分类表是 `reason_taxonomy_v2.json`，正式指标仍由指标流程计算。

### 已归档的独立维度文字分析

`dimension_report_analysis.py`、`prompts/zh/model_report_dimensions_v1.md` 和
`tests/test_dimension_report_analysis.py` 已保存于 Git 提交 `d639b70`，随后从当前代码中移除。
需要找回时，可从该提交恢复原文件。归档提交仅保存这三个文件，不是可独立运行的完整版本。
它们对应此前移除的独立“维度表现分析”，不能与当前 `track_report_analysis.py` 混淆。
当前赛道分析只作为综合分析的输入，不恢复单独维度文字章节或全维度汇总。

### 其他独立工作

| 文件 | 用途 |
| --- | --- |
| [trajectory_viewer/export_work_orders.py](../trajectory_viewer/export_work_orders.py) | 导出人工复核工单，与自动新增模型流程分开 |
| [scripts/single_turn_text_pipeline.py](../scripts/single_turn_text_pipeline.py) | 单轮文本任务数据清洗/处理流水线，与当前多轮榜单分开 |
| [scripts/bootstrap_venv.sh](../scripts/bootstrap_venv.sh) | 准备宿主机统一 Python 环境；不是沙箱运行时下载依赖 |
| [requirements-host.txt](../requirements-host.txt) | 宿主机依赖清单；与沙箱镜像依赖分开 |
| [trajectory_viewer/leaderboard_server.py](../trajectory_viewer/leaderboard_server.py) | 发布选定 HTML；服务能力属于主线支撑，压缩优化另行暂停 |

页面性能优化已暂停。服务文件中有尚未完成专项验证、未重启生效的压缩/缓存改动，
不要把文件存在或代码已写入理解成该优化已验收或已上线。

## 6. 21 个已修改文件分别改了什么

下表是整理前相对 Git 基线的摘要；不把已有工作区改动都归因于同一次需求。

| 已修改文件 | 当前差异的主要用途 |
| --- | --- |
| [.gitignore](../.gitignore) | 忽略本地新模型配置，避免误提交 |
| [AGENTS.md](../AGENTS.md) | 增加直连运行手册索引，以及新增页面/报告内容须确认的约束 |
| [arena/README.md](README.md) | 增加接入和报告入口；本次再添加文件导航 |
| [arena/GENERATION.md](GENERATION.md) | 说明 direct/relay 连接模式和完整工具冒烟参数 |
| [arena/LEADERBOARD.md](LEADERBOARD.md) | 补充指标后处理、缓存、16 类败因等使用说明 |
| [arena/config.json](config.json) | 当前 judge 模型、超时和重试配置等；这是评测口径配置，不是独立报告模型配置 |
| [arena/gen_trajectories.py](gen_trajectories.py) | 支持 direct/relay、完整冒烟、相应运行校验与脱敏代码指纹 |
| [arena/run_arena.py](run_arena.py) | 调整裁判请求的重试次数语义和错误信息 |
| [arena/build_leaderboard.py](build_leaderboard.py) | 出榜后可显式衔接独立指标后处理 |
| [arena/postprocess_leaderboard.py](postprocess_leaderboard.py) | 固定分类表、16 类败因、结果验证和进度输出等 |
| [arena/postprocess_direct7.json](postprocess_direct7.json) | 指向正式 16 类败因分类表 |
| [arena/export_html.py](export_html.py) | 新模型标记、二级分类校验、共享赛道组件的导出连接 |
| [arena/report_template.html](report_template.html) | 榜单模板：报告入口、新模型默认体检、16 类展示、共享新章节及初始化修复 |
| [arena/tests/fixtures/fake_task_runner.py](tests/fixtures/fake_task_runner.py) | 测试夹具按 direct/relay 记录连接方式 |
| [arena/tests/test_gen_trajectories.py](tests/test_gen_trajectories.py) | 验证轨迹生成新增参数与连接模式 |
| [arena/tests/test_export_html.py](tests/test_export_html.py) | 验证新模型标记、分类导出及总榜数据不变 |
| [sandbox-image/README.md](../sandbox-image/README.md) | 补充直连模型运行手册及已验证实验的说明 |
| [sandbox-image/run_task_eval.py](../sandbox-image/run_task_eval.py) | 复用共享凭证脱敏实现，保留既有对外调用接口 |
| [sandbox-image/test_run_task_eval_redaction.py](../sandbox-image/test_run_task_eval_redaction.py) | 验证共享脱敏调用和兼容行为 |
| [scripts/filter_single_turn_quality.py](../scripts/filter_single_turn_quality.py) | 单轮数据质量过滤的输出/检查处理，不是当前多轮榜单主流程 |
| [trajectory_viewer/README.md](../trajectory_viewer/README.md) | 增加人工复核工单导出及字段映射说明入口 |

## 7. 新增文档看哪份

| 文档 | 内容与适用范围 |
| --- | --- |
| [ADD_MODEL.md](ADD_MODEL.md) | 新模型配置、完整执行、进度、缓存与续跑；首选操作手册 |
| [HTML_REPORT.md](HTML_REPORT.md) | 榜单 HTML、模型体检、分赛道、代表模型和能力卡片口径 |
| [MODEL_REPORT.md](MODEL_REPORT.md) | 新版强模型报告、独立入口、三阶段缓存与旧入口兼容 |
| [MODEL_REPORT_SOURCES_ZH.md](MODEL_REPORT_SOURCES_ZH.md) | 历史七模型/Gemma 示例的数据来源说明；其中七类、七案例和旧分析模型不是当前默认 |
| [REASON_TAXONOMY.md](REASON_TAXONOMY.md) | 分类体系发现、合并、修订与固定分类的研究记录 |
| [trajectory_viewer/LEADERBOARD.md](../trajectory_viewer/LEADERBOARD.md) | 发布指定榜单和报告 HTML，固定路由与服务边界 |
| [trajectory_viewer/docs/WORK_ORDER_EXPORT.md](../trajectory_viewer/docs/WORK_ORDER_EXPORT.md) | 人工复核工单导出 |
| [sandbox-image/DIRECT_MODEL_RUNBOOK.md](../sandbox-image/DIRECT_MODEL_RUNBOOK.md) | 实测直连服务、端口暴露和代理/TLS排查 |
| [sandbox-image/MODEL_DEPLOYMENTS.md](../sandbox-image/MODEL_DEPLOYMENTS.md) | 已记录的模型部署信息；运行时仍以实际配置为准 |
| [docs/project_work_report_zh.md](../docs/project_work_report_zh.md) | 面向汇报的项目工作说明，含历史/其他分支工作，不是当前入口配置 |
| [docs/single_turn_text_pipeline.md](../docs/single_turn_text_pipeline.md) | 单轮文本数据处理流程 |

## 8. 新增测试与浏览器检查

以下是整理前新增的测试文件。它们用于维护验证，日常评测不需要逐个执行。

| 新增文件 | 验证范围 |
| --- | --- |
| [tests/test_add_model.py](tests/test_add_model.py) | 总入口、缓存、漂移拒绝、独立强模型与新版报告完整衔接 |
| [tests/test_admission_progress.py](tests/test_admission_progress.py) | 只读进度、去重和三阶段报告计数 |
| [tests/test_diagnostics.py](tests/test_diagnostics.py) | 首次运行、重试、错误与恢复指标 |
| [tests/test_dimension_leaderboard.py](tests/test_dimension_leaderboard.py) | 分类验证、胜率、名次与覆盖 |
| [tests/test_category_report.py](tests/test_category_report.py) | 按败因选择不同对战、新版报告和独立入口 |
| [tests/test_category_report_writer.py](tests/test_category_report_writer.py) | Messages请求、缓存、引用验证和三阶段顺序 |
| [tests/test_model_report.py](tests/test_model_report.py) | 共享报告数据、原运行与败方证据一致性 |
| [tests/test_model_report_automation.py](tests/test_model_report_automation.py) | 通用分析、引用检查、旧选题兼容和综合证据 |
| [tests/test_classify_loss_reasons.py](tests/test_classify_loss_reasons.py) | 固定分类、原句、缓存和分类结果 |
| [tests/test_extract_valid_judge_reasons.py](tests/test_extract_valid_judge_reasons.py) | 原裁判理由筛选与运行匹配 |
| [tests/test_discover_judge_reasons.py](tests/test_discover_judge_reasons.py) | 研究阶段标签发现 |
| [tests/test_merge_reason_labels.py](tests/test_merge_reason_labels.py) | 标签合并、映射和复核 |
| [tests/test_summarize_reason_taxonomy.py](tests/test_summarize_reason_taxonomy.py) | 分类体系提议与覆盖检查 |
| [tests/test_revise_reason_taxonomy.py](tests/test_revise_reason_taxonomy.py) | 离线分类修订与一致性 |
| [tests/check_leaderboard_browser.py](tests/check_leaderboard_browser.py) | 总榜、矩阵、体检等页面交互与布局 |
| [tests/check_dimensions_browser.py](tests/check_dimensions_browser.py) | 分赛道、筛选与证据展示 |
| [tests/check_track_leaders_browser.py](tests/check_track_leaders_browser.py) | 赛道代表模型 |
| [tests/check_model_abilities_browser.py](tests/check_model_abilities_browser.py) | 模型能力卡片、优势和待提升展开 |
| [tests/check_model_report_browser.py](tests/check_model_report_browser.py) | 报告展示、筛选与案例证据 |
| [trajectory_viewer/tests/test_leaderboard_server.py](../trajectory_viewer/tests/test_leaderboard_server.py) | HTML服务路由等既有行为；暂停中的压缩改动尚缺专项验收 |
| [trajectory_viewer/tests/test_export_work_orders.py](../trajectory_viewer/tests/test_export_work_orders.py) | 人工复核工单导出 |
| [scripts/test_single_turn_text_pipeline.py](../scripts/test_single_turn_text_pipeline.py) | 单轮文本数据处理 |

## 9. 配置、源码与运行结果不要混在一起

| 类型 | 典型位置 | 含义 |
| --- | --- | --- |
| 可复用源码、模板与正式分类表 | `arena/*.py`、模板 HTML、`prompts/`、`reason_taxonomy_v2.json` | 功能实现，按版本维护 |
| 本地配置与凭证 | `arena/new_model.local.json`、忽略的 env 文件 | 本机连接设置；不要提交密钥 |
| 题目和分类副本 | `data/14_final/` | 原始评测题目与独立展示分类；不在本次 Git 清单 |
| 原始轨迹 | `sandbox-image/results/` 或接入输出下的 `trajectories/` | 被测模型执行记录，不是榜单 HTML |
| 接入产物与判定缓存 | `arena/out/<接入版本>/` | `pipeline.json`、对战、指标、榜单、报告及缓存 |
| 历史独立展示版/报告版 | `arena/out/<展示或报告版本>/` | 从同一批已有结果导出的不同展示或分析版本 |

当前 MiniCPM 的三个关键结果位置：

- 原始接入与完成指标：`arena/out/minicpm5_first300_20261015_v2/`。
- 分赛道榜单：`arena/out/minicpm5_dimensions_confirmed_r3_v1/leaderboard.html`。
- 最新三阶段报告：`arena/out/minicpm5_dimensions_confirmed_r3_two_stage_v1/report.html`。

以上是产物位置，不表示服务进程当前存活。网页服务通过 `--html` 和 `--report-html` 显式选择产物，
不会自动追踪哪个目录最新。不要仅为了重新查看或发布网页而重跑 judge。

代码/输入指纹变化后，旧接入目录不会自动迁移；新评测使用新的输出目录。
已有完成批次需要更新展示或报告时，用独立导出入口，保留原始结果与来源记录。
