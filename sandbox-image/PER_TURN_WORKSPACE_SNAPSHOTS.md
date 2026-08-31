# 逐轮工作区差异与按需文件快照

状态：已按“每轮扫描、仅有变化时保存快照”的规则在本地实现，尚未提交。

记录日期：2026-08-24

## 目标

在每一轮 assistant 完成后扫描沙盒工作区。除现有的 `user_message`、
`assistant_text`、`tools` 和 `finishes` 外，在对应的 `turn_logs[]` 中增加：

- `workspace_diff`：相对于本轮开始前的新增、修改和删除文件。
- `workspace_snapshot`：有变化时保存本轮结束状态的全部普通文件；无变化时为
  `null`，不占用快照磁盘空间。

任务完成时现有的顶层 `artifacts` 和 `workspace_diff` 保持不变。

## 轨迹字段

```json
{
  "idx": 2,
  "user_message": "...",
  "assistant_text": "...",
  "tools": [],
  "finishes": [],
  "workspace_diff": {
    "created": ["输出/result.docx"],
    "modified": ["草稿.md"],
    "deleted": ["临时文件.txt"]
  },
  "workspace_snapshot": {
    "root": "sandbox-image/results/<task>__<timestamp>.snapshots/turn_002",
    "file_count": 3,
    "total_bytes": 12345,
    "files": [
      {
        "path": "输出/result.docx",
        "bytes": 12000,
        "sha256": "...",
        "snapshot_path": "sandbox-image/results/<task>__<timestamp>.snapshots/turn_002/输出/result.docx"
      }
    ]
  }
}
```

## 文件保存规则

完整快照拟保存到：

```text
<out_dir>/<task_id>__<timestamp>.snapshots/
├── turn_001/
├── turn_002/
└── turn_003/
```

- 每个 `turn_<idx>` 保存该轮结束时全部普通文件的完整内容。
- 仅当该轮存在新增、修改或删除时创建 `turn_<idx>` 目录。
- 排除 `.git`，忽略目录、符号链接等非普通文件。
- 使用临时目录写入，全部成功后再原子重命名为正式快照目录。
- 轨迹只保存项目相对路径、大小和 SHA-256，不把二进制内容嵌入 JSON。

## 差异基线规则

1. 第一轮以初始 `workspace_files` 为基线。
2. 后续轮次以上一轮结束时的文件 SHA-256 映射为基线。
3. 如果本轮配置了 `attachments`，先将附件写入沙盒，再更新本轮基线。
4. 因此 runner 注入的附件不计入 assistant 创建或修改的文件。
5. 无变化轮次仍记录空 `workspace_diff`，但 `workspace_snapshot` 为 `null`。
6. 删除文件仅出现在 `workspace_diff.deleted`；其上一版本可从此前最近一次快照读取。

## 计划修改点

在 `run_task_eval.py` 中：

1. 增加 `persist_workspace_snapshot(...)`，保存完整文件副本并生成清单。
2. 增加 `capture_turn_workspace(...)`，归档工作区、计算 SHA-256 和逐轮 diff；
   仅在 diff 非空时调用快照保存。
3. 在 `run_one_task(...)` 中维护 `current_workspace_hashes`。
4. 每轮附件注入后记录 `turn_workspace_before`。
5. 每轮 assistant 完成后调用快照函数，并把结果写入 `turn_logs[]`。
6. 成功轨迹增加
   `workspace_snapshot_storage: "project_relative_paths_when_changed"`。
7. 失败轨迹通过 `completed_turns` 保留已经完成轮次的快照清单。
8. 日志在有变化时记录快照清单，无变化时明确记录未保存快照。

## 测试要求

- 同一轮同时覆盖 created、modified 和 deleted。
- 验证未改变文件也存在于完整快照中。
- 验证整轮无变化时不创建快照目录且 `workspace_snapshot` 为 `null`。
- 验证每个清单项的大小、SHA-256 和 `snapshot_path`。
- 验证附件注入不会被记录为 assistant 创建。
- 验证压缩包路径穿越被拒绝。
- 验证失败轨迹仍保留已完成轮次的信息。

## 成本与后续选择

完整快照的磁盘占用近似等于“发生文件变化的轮次 × 当轮工作区大小”。当前选择是：

- 每轮扫描并保存 diff，便于可视化页面按轮展示。
- 无变化轮次不落盘快照。
- 有变化轮次保存完整状态，避免回放时逐层合并增量文件。
