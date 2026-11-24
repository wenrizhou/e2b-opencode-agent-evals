# Trajectory Comparison Viewer

一个便携、无需安装第三方运行时依赖的 `sandbox_trajectory.v1` 双轨迹对比与 Rubric 标注页面。

将 Arena 正常对战导出为新标注页面使用的 `trajectory_work_order.v1` JSONL 和 ZIP，见
[工单导出与逐字段映射](docs/WORK_ORDER_EXPORT.md)。导出器为 `export_work_orders.py`，
与本页 `server.py` 直接加载原始轨迹的入口分开。

它同时读取两个具有相同 `task_id` 的独立运行，分别使用各自的 trajectory、逐轮
snapshots 和 task_assets，按轮展示共享 Query、两个模型的 Assistant 回复和文件结果。

## 启动

```bash
cd trajectory_viewer
python3 server.py --data \
  /path/to/run-a/trajectory.json \
  /path/to/run-b/trajectory.json \
  --rubrics /path/to/trajectories_with_rubrics.jsonl \
  --annotations /path/to/trajectory_pair_annotations.jsonl \
  --port 8765
```

然后打开：

```text
http://127.0.0.1:8765
```

也可以只浏览尚未运行的 `sandbox_task.v1` 题目，或浏览已经跑完的完整轨迹。
「题目浏览」只展示一类数据：

- 传入的是完整轨迹（`--data`）：按单条完整轨迹展示 Query、Assistant、工具调用和文件结果；
- 传入的只有题目（`--tasks`）：只展示 User Query、附件和初始工作区。

如果两种都传了，题目浏览优先用完整轨迹，不会再并排列出「仅题目」。传入两条轨迹时，题目浏览仍然可以逐条打开；轨迹对比页仍要求同一 `task_id` 下至少两条运行。

```bash
cd trajectory_viewer
python3 server.py \
  --tasks ../data/07_single_turn/tasks_single_turn_selected.jsonl \
  --port 8765
```

同时传入 `--data` 和 `--tasks` 时，可以在“轨迹对比”和“题目浏览”之间切换。

也可以把 JSON/JSONL 文件放入本目录的 `data/`。若该目录为空，`--open`
会回退到仓库根目录的 `data/10_viewer_samples/`：

```bash
python3 server.py --open
```

页面按 `task_id` 分组。一个任务至少需要两条独立轨迹才能进入对比。

`--rubrics` 指向包含顶层 `rubrics` 字段的轨迹 JSON/JSONL 文件；每个任务按
`task.task_id` 匹配同一套 `turn_rubrics.v1` 检查标准。当前项目中如果没有显式传参，
服务会自动读取
`data/09_eval_trajectories/trajectories_education_20260824_162127_5_with_rubrics.jsonl`；没有该文件时，则尝试使用
轨迹自身内嵌的 Rubric。原始轨迹、快照和输入附件始终只读。

未指定 `--annotations` 时，确认后的结果保存到：

```text
trajectory_viewer/annotations/trajectory_pair_annotations.jsonl
```

标注文件不要放入 `trajectory_viewer/data/`，避免自动发现模式将标注记录误认为轨迹。

## 推荐目录结构

```text
run-a/
├── trajectory.json
├── snapshots/
│   ├── turn_001/
│   └── turn_002/
└── task_assets/
    └── <task_id>/

run-b/
├── trajectory.json
├── snapshots/
└── task_assets/
    └── <task_id>/
```

查看器同时兼容 runner 写入的项目相对 `snapshot_path` 与 artifact 路径。

## 页面能力

- 独立浏览 `sandbox_task.v1` 任务定义，无需模型轨迹；
- 浏览 `--data` 传入的完整轨迹（Query、Assistant、工具、文件结果）；
- 按相同 `task_id` 选择两个不同模型运行；
- 按 `turn.idx` 对齐轮次；
- User Query 作为共享内容只展示一次，不比较 Query；
- 两个 Assistant 最终回复以安全 Markdown 富文本并排展示，不做红绿差异着色；
- 本轮输入文件只展示一次，不检查两侧输入是否一致；
- 页面内滚动查看输入文件、新增文件和修改文件；
- Markdown 文件默认渲染标题、列表、表格和代码块，可切换查看源码；
- 点击“完整查看”进入独立文件页面；
- 文件结果分别展示每个模型本轮自己的 before/after；
- 新增、修改、删除文件均有明确状态；
- 红绿 Git 风格用于单个模型自己的修改前/后；
- 不提供跨模型文件结果 Diff 或统一 Diff；
- 无逐轮快照的旧轨迹仍可查看对话，并明确提示文件版本不可用；
- 每轮为运行 A、B 展示完全相同的 Rubric Checklist，分别选择 Yes、No、Unknown；
- 检查项可展开查看 Yes/No/Unknown 判断标准和关键项标记；
- 每侧可展开本轮真实证据：Assistant 最终回复、工具输入/输出/错误、附件、输入文件和文件变化；
- 每轮分别选择 A 更好、B 更好、两侧都好或两侧都不好；
- 只有全部轮次检查项与单轮判定填写完成，最后一轮才允许选择整体轨迹结论；
- 点击确认后，将完整的原始 Query、两条轨迹、Rubric 快照、逐项标注及判定追加到 JSONL；
- 已完成任务在左侧显示绿色；修改已确认记录会生成新的追加版本，而不是覆盖旧记录。

## 标注结果格式

每次确认追加一行 `trajectory_pair_annotation.v1` JSON，主要字段如下：

```json
{
  "comparison_id": "cmp_...",
  "revision": 1,
  "task_id": "...",
  "original_query": "第一轮用户原始问题",
  "rubric": {"sha256": "...", "snapshot": {}},
  "runs": {"a": {}, "b": {}},
  "turns": [
    {
      "turn_index": 1,
      "user_query": "本轮原始问题",
      "assistant": {"a": "运行 A 回复", "b": "运行 B 回复"},
      "rubric_results": [
        {"checkpoint_id": "task.t1.c1", "a": "yes", "b": "unknown"}
      ],
      "turn_verdict": "a_better"
    }
  ],
  "overall_verdict": "a_better",
  "trajectory_snapshots": {"a": {}, "b": {}},
  "confirmed_at": "2026-08-25T10:00:00+08:00"
}
```

单轮和整体结论使用 `a_better`、`b_better`、`both_good`、`both_bad`。同一组运行
再次确认时保留 `comparison_id`，增加 `revision` 并记录 `supersedes_revision`。

## 支持的文件

文本、代码、JSON、CSV、DOCX、XLSX、PDF 和常见图片均可在页面查看。详细能力和
限制见 [docs/FILE_PREVIEW_SUPPORT.md](docs/FILE_PREVIEW_SUPPORT.md)。

## 实现文档

数据解析、API、文件版本和安全规则见
[docs/COMPARISON_VIEW_IMPLEMENTATION.md](docs/COMPARISON_VIEW_IMPLEMENTATION.md)。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

Markdown 文件的真实浏览器回归测试为 `tests/test_file_preview_browser.py`。已有 Playwright
和本地 Chromium 的开发环境可执行：

```bash
VIEWER_TEST_CHROMIUM=/path/to/chromium python3 -m unittest tests.test_file_preview_browser -v
```

未配置时这些浏览器测试会跳过，查看器运行本身不需要这些依赖。

## 命令参数

```text
--data FILE [FILE ...]  一个或多个 trajectory JSON/JSONL 文件
--rubrics FILE          统一的 turn_rubrics.v1 轨迹 JSON/JSONL
--annotations FILE      已确认对比标注的追加式 JSONL 输出文件
--host HOST             监听地址，默认 127.0.0.1
--port PORT             监听端口，默认 8765
--scan-interval SECONDS 数据扫描间隔；0 表示关闭后台扫描
--open                  启动后打开默认浏览器
```

页面不会修改轨迹、快照或输入文件，只向独立标注 JSONL 追加确认结果。监听 `0.0.0.0`
时应通过可信网络和防火墙限制访问。

Markdown 渲染使用随项目保存的 Marked 和 DOMPurify，不需要联网加载。版本、许可证和
校验信息见 [docs/THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md)。
