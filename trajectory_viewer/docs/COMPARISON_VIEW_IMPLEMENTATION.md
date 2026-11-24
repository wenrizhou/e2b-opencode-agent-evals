# 双轨迹对比页实现说明

## 目标

查看器同时读取两个相同 `task_id` 的独立轨迹。每个运行都拥有自己的 trajectory、逐轮
snapshots 和 task_assets。轨迹、快照与输入文件只读；人工标注单独追加到新的 JSONL。

页面展示：

- 每轮共享 User Query，仅展示一次；
- 两个运行的 Assistant 最终回复，以安全 Markdown 富文本并排展示，不做差异着色；
- 本轮共享输入文件，仅展示一次，不进行一致性检查；
- 每个模型相对于自己轮次开始状态的文件增删改；
- 两个运行分别选择自己的输出文件，在该轮结束状态下独立预览。
- 同一 Rubric 在 A/B 两侧分别填写 Yes、No、Unknown；
- 展开从轨迹读取的本轮证据，并作出单轮及整条轨迹判定；
- 完整标注确认后追加保存，修改已确认结果时产生新 revision。

页面不提供统一 Diff，也不会对 Assistant 回复使用红绿标记。

## 运行目录

推荐把每个运行整理为独立目录：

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

启动时同时传入两个 trajectory：

```bash
python3 server.py --data \
  /path/to/run-a/trajectory.json \
  /path/to/run-b/trajectory.json \
  --rubrics /path/to/trajectories_with_rubrics.jsonl \
  --annotations /path/to/trajectory_pair_annotations.jsonl
```

查看器也兼容 runner 记录的项目相对 `snapshot_path` 和 `artifact` 路径。

## 后端模块

- `run_bundle.py`：把 trajectory、来源路径和运行元数据绑定为独立运行。
- `comparison.py`：按 `task_id` 分组、对齐轮次、提取共享 Query 和两侧最终回复。
- `file_access.py`：从各运行自己的 task_assets、历史快照和 artifacts 恢复文件版本。
- `file_preview.py`：生成文本、DOCX、XLSX、PDF 和图片预览描述。
- `file_diff.py`：生成左右对照行，不生成统一 Diff。
- `rubric_catalog.py`：按 `task_id` 加载、校验统一 `turn_rubrics.v1`。
- `annotation_store.py`：服务端完整性校验、追加写入、revision 与最新状态索引。
- `server.py`：提供 JSON API、静态资源、原始文件和 Range 请求。

## 前端模块

- `comparison-page.js`：任务、运行、轮次选择以及主页面状态。
- `annotation-state.js`：保存未确认的逐项选择、完整度和提交数据。
- `rubric-review.js`：双侧 Checklist、证据、单轮与整体判定 UI。
- `markdown-renderer.js`：解析 Assistant 回复及文件 Markdown、清理 HTML 并加固外部链接。
- `file-viewer.js`：页面内滚动预览和按需分段加载，Markdown 默认渲染并可切换源码。
- `diff-viewer.js`：单个模型修改前/后的左右对照。
- `file-page.js`：独立完整文件页面。

## 文件版本规则

### 输入文件

输入文件从运行 A 的 `task_assets` 展示一次。服务端不会计算 A/B 输入文件哈希，也不会
向前端返回一致性检查结果。

### 模型各自修改

对于运行 A 或运行 B：

```text
before = 本轮附件注入完成、模型执行之前的状态
after  = 本轮模型执行结束后的 workspace_snapshot
```

新增文件的 before 为空，删除文件的 after 为空。

页面和服务端不提供跨模型文件结果对比。文件结果区域只展示运行 A、运行 B 在当前轮
各自真实的 before/after 变更。

## Rubric 与证据

统一 Rubric 由 `--rubrics` 指定的 JSON/JSONL 加载。顶层结构为 `rubrics`，每个任务使用
`task.task_id` 匹配；每轮使用 `turn_index` 匹配轨迹的 `turn.idx`。只有轨迹轮次与
Rubric 轮次完全一致时才允许确认。没有显式 Rubric 文件时，可以使用轨迹内嵌 Rubric；
若 A/B 内嵌版本不一致，则阻止确认，不进行静默合并。

每侧“本轮证据”均来自该侧原始轨迹和文件目录，不重新调用模型或工具：

```text
最终回复        = turn_logs[].assistant_text
工具调用/结果   = turn_logs[].tools[]
附件            = task.turns[].attachments
输入文件内容    = task_assets
文件变化        = turn_logs[].workspace_diff
变更后文件内容  = turn_logs[].workspace_snapshot + snapshots/
```

缺失字段直接显示“未记录”，不根据另一条轨迹或最终输出反推。

## 标注保存规则

前端仅提交 checkpoint ID 与人工选择；服务端会从当前加载的两条轨迹和统一 Rubric 重建
记录，防止客户端替换 Query、Assistant 回复或 Rubric。确认前必须满足：

1. 每个 checkpoint 的 A/B 都选择 `yes`、`no` 或 `unknown`；
2. 每轮选择 `a_better`、`b_better`、`both_good` 或 `both_bad`；
3. 所有轮次完成后，选择同样四种枚举之一作为整条轨迹结论；
4. 提交的 Rubric SHA-256 与当前服务端版本一致。

保存记录包含完整 A/B 原始轨迹、Rubric 快照、每轮原始 Query/Assistant 回复、所有选择和
结论。文件使用进程锁和文件锁追加写入并 `fsync`。同一有序 A/B 运行组合保留稳定的
`comparison_id`；再次确认增加 revision 和 `supersedes_revision`，旧行不覆盖。

## API

```text
GET  /api/browse
GET  /api/browse/detail?kind=task|trajectory&id=<entry_id>
GET  /api/comparison-tasks
GET  /api/comparison?left=<run_id>&right=<run_id>
GET  /api/annotation-status
GET  /api/annotation?left=<run_id>&right=<run_id>
POST /api/annotation/confirm
GET  /api/file/preview?run=<run_id>&turn=<n>&path=<path>&version=input|before|after
GET  /api/file/raw?run=<run_id>&turn=<n>&path=<path>&version=input|before|after
GET  /api/file/diff?mode=intra&run=<run_id>&turn=<n>&path=<path>
GET  /api/file/diff?mode=cross&left=<run_id>&right=<run_id>&turn=<n>&path=<same_path>
```

## URL 状态

对比页使用查询参数保存选择状态：

```text
/?task=<task_id>&left=<run_id>&right=<run_id>&turn=2&result=cross&left_file=<a>&right_file=<b>&cross_view=preview
```

独立文件页：

```text
/file.html?type=preview&run=<run_id>&turn=2&path=output.md&version=after
/file.html?type=diff&mode=cross&left=<run_a>&right=<run_b>&turn=2&path=output.md
```

## 安全边界

- 所有逻辑路径拒绝绝对路径和 `..`；
- 文件只从当前运行允许的 task_assets、snapshots 和 artifacts 中解析；
- SVG 作为文本返回，不执行脚本；
- 文件预览中的 HTML、SVG 和代码均以转义文本展示；
- Assistant 回复和 Markdown 文件预览先由 Marked 解析，再由 DOMPurify 按标签白名单清理；
- Markdown 渲染不允许图片、脚本、样式、表单、嵌入页面或事件属性；
- 文件原始内容接口保持只读；
- 标注输出路径由服务启动参数限定，前端不能选择任意写入路径；
- 服务端限制标注请求体大小，并重新校验全部 checkpoint ID、选择值和 Rubric 哈希。

## 旧轨迹兼容

没有逐轮 `workspace_snapshot` 的旧轨迹仍可展示 Query 和 Assistant 回复。无法恢复的
文件版本会明确显示“无法预览”，不会猜测或伪造内容。
