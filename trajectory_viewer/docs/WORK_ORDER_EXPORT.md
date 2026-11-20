# Arena 对战转换为人评工单

`trajectory_viewer/export_work_orders.py` 把已保存的 Arena 对战转换为
`sample_trajectory_work_order.v1.ab.zip` 使用的 `trajectory_work_order.v1`。
只使用 Python 标准库，不调用模型、judge、E2B 或对象存储，不修改原始数据或标注。

两种布局的 ZIP 均在开始压缩时读取一次北京时间（`Asia/Shanghai`），按
`YYYYMMDD_HHMMSS.zip` 命名，例如 `20261112_153025.zip`。`sample` 布局的 ZIP
保存在 `--out` 目录旁，`shared` 布局保存在 `--out` 目录内。包内目录和 JSONL
名称仍由原有布局及 `--out` 决定，附件 URL 仍由 `--asset-base-url` 决定。
manifest 和终端统计记录 `zip_name`、绝对路径 `zip_path` 和带时区的
`packaged_at`；`--dry-run` 不打包，也不生成这些打包字段。同名 ZIP 已存在时
报错，稍后重试，不覆盖已有文件。

## 2026-10-20 样例目录导出

本批按用户确认使用 `sample` 布局，每题按对战 UID 排序最多取两场正常对战。
131 题各两场，2 题各一场，共 133 题、264 场；4 题没有正常对战，不生成占位工单。

```bash
python3 trajectory_viewer/export_work_orders.py \
  --battles arena/out/minicpm5_first300_20261015_v2/battles.jsonl \
  --tasks data/14_final/tasks_with_rubrics.jsonl \
  --out data/trajectory_work_order_20261020 \
  --layout sample \
  --per-task-limit 2 \
  --asset-base-url https://udc-data.obs.cn-north-4.myhuaweicloud.com/trajectory/trajectory_work_order_20261020
```

```text
data/
  trajectory_work_order_20261020/
    trajectory_work_order_20261020.jsonl
    <task_id>/
      input/...                    同题多场对战共用的输入附件
    <question_id>/
      a/...                        A 模型产物
      b/...                        B 模型产物
  <YYYYMMDD_HHMMSS>.zip             打包时的北京时间
  trajectory_work_order_20261020.alignment.jsonl
  trajectory_work_order_20261020.manifest.json
```

ZIP 只含与 `--out` 同名的数据目录；私有对齐索引和导出记录在数据目录及 ZIP 外。
`question_id` 仍为 `<task_id>__<battle_uid>`，同题的不同对战不会混用 A/B 文件。
输入附件共用 `<task_id>/input/<文件路径>`，目录和 URL 不包含对战 UID；
模型产物使用 `<question_id>/a|b/<文件路径>`，保留对战区分。
`url` 为上述 HTTPS 前缀加对应文件路径，目录名与 URL
前缀末段必须一致，不生成 `package/` 或 `assets/runs/`。
同一侧同一路径有多个不同内容的轮次版本时，在文件名后缀前添加 `__turn_001` 等轮次标记；
相同内容复用文件，遇到真实文件重名再加数字避让。JSON 的显示 `name` 保留原始文件名。
仍保留原有文件子目录，不增加轮次目录。中文和空格使用标准 URL 编码。
脚本仅生成本地文件及地址，不上传对象存储，不保证远程地址已可访问。

只有一场的题目是 `test30k_realuser_multiturn_001_zh`、
`test30k_realuser_multiturn_014_zh`。没有正常对战的四题是 `mined_multiturn_009_zh`、
`mined_multiturn_011_zh`、`test30k_realuser_multiturn_019_zh`、
`tooluse_education_research_other_multiturn_027_zh`；具体清单保存在 manifest。

下文的 `shared` 目录说明用于保留此前转换器行为；本批使用上述 `sample` 命令。

## 输入与筛选

- `--battles`：带 `run_choice.a/b` 的完整 `battles.jsonl`。
- `--tasks`：带顶层 `task_id`、任务定义和 `rubrics` 的任务 JSONL，例如
  `data/14_final/tasks_with_rubrics.jsonl`。
- `--task-assets`：输入附件根目录；默认使用 `--tasks` 同级的 `task_assets/`。
- `--project-root`：原始相对轨迹、snapshot、artifact 路径的解析根，默认仓库根目录。

- `--include-model`：按模型显示名精确筛选；可重复传入多个值，保留 `model_a` 或 `model_b` 命中的对战。筛选只作用于导出，不修改原始 `battles.jsonl`。

仅保留 `decided_by == "judge"` 且 `run_choice.a.status`、`run_choice.b.status`
均为 `completed` 的对战。保留原始 A/B 顺序，不追加配对，不以重试结果替换原运行。
规则判定、跳过记录等按原因计数，不进入工单。

每条轨迹都要通过原始文件 SHA-256、`sandbox_trajectory.v1`、`run_status` 和
`redaction.applied` 校验。A/B 任务定义必须一致，任务、运行日志与 Rubric 轮次必须一致。
任务文件题面允许先应用仓库既有脱敏规则再与轨迹比较；输出始终采用轨迹中的安全题面。
缺少 Rubric、判断标准或文件、哈希不符、轮次不符、重复 UID 均报错，不静默补写。

## 运行

从仓库根目录先做全量只读校验：

```bash
python3 trajectory_viewer/export_work_orders.py \
  --battles arena/out/minicpm5_first300_20261015_v2/battles.jsonl \
  --tasks data/14_final/tasks_with_rubrics.jsonl \
  --out data/viewer_direct8_work_orders_20261016 \
  --dry-run
```

去掉 `--dry-run` 即执行导出。输出目录必须不存在，避免覆盖历史工单。
当前示例输出目录已生成验证包，再次执行时换用新的目录名。
`--limit 5` 可只验证或导出按 `(task_id, uid)` 稳定排序后的前五场；这不是随机抽样。

如新页面需要绝对链接，导出时增加：

```bash
--asset-base-url https://files.example/trajectory/direct8/package
```

该地址应对应整个导出 `package/` 的服务根；URL 会在其后拼接 `assets/...`。
未指定时，URL 为相对于 `package/` 的路径。脚本不会上传文件或启动文件服务，不能仅凭
ZIP 已包含文件就假设新页面支持相对 URL。更换地址需导出到新目录。

## 输出结构

```text
<out>/
  <YYYYMMDD_HHMMSS>.zip             只含 package/，可交给新页面导入
  package/
    work_orders.jsonl              每行一场对战，顶层字段与样例相同
    assets/input/<task_id>/...      共享输入附件
    assets/runs/<run_sha256>/
      turn_001/...                 对应轮次的新增、修改文件
      turn_002/...
  alignment.jsonl                  人机对齐索引，包含 LLM 判定，不在 ZIP 中
  manifest.json                    输入哈希、筛选数量、告警与脱敏副本清单
```

不要把 `alignment.jsonl` 发给标注者，也不要把整个输出根目录当作公开文件服务根。
需要供页面访问的只有 `package/`。

## 字段映射

下表中的“对战”指 `--battles` 每行，“轨迹”指 `run_choice` 指向的原始文件，
“Rubric”指 `--tasks` 中与原始 `task_id` 匹配的 `rubrics`。
`s` 表示 `a` 或 `b`；同一轮按 `idx` / `turn_index` 对齐。

### 工单与轮次

| 原始字段 | 目标字段 | 转换规则 |
|---|---|---|
| 格式常量 | `schema_version` | 固定 `trajectory_work_order.v1` |
| 对战 `task_id`、`uid` | `question_id` | `<task_id>__<uid>`，同一道题不同对战拥有不同工单 ID |
| 任务 `title` | `title` | 原样保留；缺失为 `""`，不自动改写题目 |
| 对战 `model_a`、`model_b` | `model_a`、`model_b` | 使用实验显示名；MiniCPM 不会被误显示为原始请求 ID `default` |
| 轨迹 `task.turns[].idx`、`turn_logs[].idx`；Rubric `turns[].turn_index` | `turns[].turn_index` | 校验轮次集合后，按轮次递增输出 |
| 轨迹 `task.turns[].user_message` | `turns[].html.q` | 保留原文；有本轮附件时追加 harness 原有的附件提示和文件名，HTML 转义后放入 `<pre>` |
| 轨迹 `turn_logs[].assistant_text` | `turns[].html.s` | 按原顺序以两个换行拼接全部文本段，HTML 转义后放入 `<pre>`；不只取最后一段，不截断，不执行原文 HTML |
| 轨迹 `turn_logs[].workspace_diff.created/modified/deleted` | `turns[].html.s` 中独立的文件变化区 | 列明新增、修改、删除文件，避免文件变化或删除信息丢失；与模型正文分开 |

回复为空时保留空正文，并在 `manifest.warnings` 记录 `empty_assistant_text`，不从工具
结果或其他轮次拼出回复。此 HTML 与样例一样以 `<pre>` 保留文本，不做 Markdown 富文本渲染。

### Rubric 检查项

每个 checkpoint 分别复制到 `turns[].labels.a[]` 和 `turns[].labels.b[]`。
保留原始 checkpoint ID，不将 UID 拼入 `tag_id`；工单范围由唯一 `question_id` 区分。

| 原始 checkpoint 字段 | 目标标签字段 | 转换规则 |
|---|---|---|
| 格式常量 | `tag_type` | 固定 `single` |
| `id` | `tag_id` | 原样保留 |
| `question` | `view_name` | 原样保留 |
| checkpoint 在本轮中的序号 | `order` | 第 n 个 checkpoint 为 `n * 10` |
| 固定选项 | `enum_list` | `yes/是`、`no/否`、`unknown/无法判断` |
| `dimension` | `rubric.dimension` | 原样保留；缺失为 `""` |
| `critical` | `rubric.critical` | 有值时必须为布尔值；缺失为 `false`，与现有查看器行为一致，不按维度推断 |
| `yes_when` | `rubric.criteria.yes` | 原样保留 |
| `no_when` | `rubric.criteria.no` | 原样保留 |
| `unknown_when` | `rubric.criteria.unknown` | 原样保留 |
| `review_flags`、是否存在 `critical` | `alignment.checkpoint_metadata[tag_id]` | 不给样例增加新字段；在独立索引保留审核提示和关键项来源状态 |

每个 checkpoint 后还会输出一个固定备注标签，方便标注者解释该检查项的选择：
`tag_type` 为 `text_box`，`tag_id` 为 `<checkpoint id>.notes`，`view_name` 为
`备注`，`order` 为对应 checkpoint 的 `order + 1`；`required` 为 `false`，
`display` 为字符串 `"true"`，`default_value_option` 为 `no`，`default_value`
和 `value` 为空字符串，`is_global` 为 `false`。备注内容不预填，不参与
checkpoint 内容校验。

不预填人工选择。当前题集缺少显式 `critical`，导出会在 manifest 中统计此情况；
`false` 在这里表示没有显式关键项标记，不表示重新评审后认定其不重要。

### 输入附件

第一轮还会加入 `task.workspace_files` 中没有被任何轮次 `attachments` 引用的初始工作区文件，
防止这类输入文件丢失。后续只放该轮明确注入的附件，不把未来轮次附件提前展示。

| 原始字段或文件 | `turns[].attachments[]` 字段 | 转换规则 |
|---|---|---|
| 轨迹 `task.turns[].attachments[]`；上述初始工作区文件的 `path` | `name` | 保留逻辑相对路径，含子目录 |
| 任务 `workspace_files[].source_path` / `task_assets/<task_id>/<path>` | `url` | 找到实际输入文件并复制到 `assets/input/<task_id>/...`；生成相对或绝对 URL |
| 文件名 | `mime` | 用标准库推断 MIME，未知为 `application/octet-stream` |
| 实际复制的文件字节 | `size` | 实际导出字节数；有原始 SHA-256 / bytes 时先核验 |

此流程直接读取任务附件根，不依赖 MiniCPM 原批次是否建立 `task_assets` 别名。

### 模型产物

| 原始字段或文件 | `turns[].artifacts.s[]` 字段 | 转换规则 |
|---|---|---|
| `turn_logs[].workspace_diff.created/modified[]` | `name` | 保留新增或修改文件的逻辑路径；同一轮去重 |
| 当轮 `workspace_snapshot.files[].snapshot_path` | `url` | 优先使用当轮快照，复制到 `assets/runs/<原轨迹 SHA-256>/turn_<轮次>/...` |
| 轨迹顶层 `artifacts[path]` | `url` 的末轮兼容来源 | 仅末轮无对应快照时允许回退最终产物，绝不用最终版本代替早期版本 |
| 实际复制的文件字节 | `size` | 实际导出字节数；当轮 snapshot 的 `sha256`、`bytes` 存在时先校验 |
| 产物路径与任务 `workspace_files[].path` 的精确匹配 | `source` | 若修改的是同名输入文件，填该输入路径；新文件为 `""`，不推断跨文件来源关系 |
| `workspace_diff.deleted[]` | 无产物链接 | 文件已删除，不生成虚构链接；删除记录放在该侧 HTML 文件变化区 |

保留所有已记录的新增、修改文件，包括模型生成的脚本和中间文件，不主观筛选“最终交付”。
文件名中的字面反斜杠编码为 `%5C`、字面 `%` 编码为 `%25` 后写 ZIP；`name` 仍为原始名称。
生成 URL 时再做 URL 编码，避免 ZIP 解包时路径含义改变或名称碰撞。

### 独立对齐索引与未输出字段

| 原始字段 | 保存位置或处理方式 |
|---|---|
| 对战 `uid`、`task_id` | `alignment.battle_uid`、`alignment.task_id`；工单 `question_id` 同时保留关联 |
| 对战 `run_choice.a/b` 全部字段 | `alignment.runs.a/b`；路径解析成绝对路径，原始文件与哈希不变 |
| 轨迹 `model`、`captured_at` | `alignment.runs.s.raw_model`、`alignment.runs.s.captured_at` |
| 完整 Rubric 内容 | 工单标签保留检查项内容；`alignment.rubric_sha256` 绑定原始 Rubric |
| 对战 `outcome`、`reason`、`ruler`、`render_meta` | `alignment.judge.*`，不会出现在工单 JSONL 或 ZIP |
| `judge_raw`、`judge_usage`、调度细节 | 不复制；由原始对战池与 UID 追溯 |
| 轨迹 `messages`、`turn_logs[].tools`、`tool_usage`、沙箱/会话/耗时等元数据 | 样例没有专用字段，本次不嵌入工单；原始轨迹保留并由 alignment 哈希追溯 |
| 人工标注答案、单轮和整体胜负 | 不生成、不预填；由新页面标注后产生 |

因此这个工单是样例兼容的人评输入，不是原始轨迹的无损归档。尤其是要求检查工具证据的
Rubric，若新页面只展示此工单而不提供原轨迹证据，标注者可能需要选 Unknown。

## 凭证与可比性

导出使用仓库已有凭证模式和当前进程已知凭证值进行扫描。UTF-8 文本附件/产物如命中，
只对导出副本应用现有 `secrets-v1` 规则，manifest 记录原始及导出哈希和路径，`size`
使用脱敏后大小。原文件绝不改写。Office/ZIP 内部成员也扫描；二进制或非 UTF-8 文件
命中则报错。工单或对齐索引中发现疑似凭证也会停止，不打印匹配值。

不会重跑模型、替换运行、改 judge 或改分数，原评测条件不变。但人评输入是完整文本和
可打开的实际文件，历史 LLM judge 输入可能截断且只提供文件清单。分析一致性时必须
记录这一信息差异；alignment 保留历史 `render_meta`。新页面能否导入、如何解析文件 URL，
仍需在该页面做实际验收；仓库现有 `server.py --data` 读取的是原始轨迹，不能直接读取工单。

## 验证

```bash
python3 -m unittest discover -s trajectory_viewer/tests -v
```

2026-10-16 当前八模型输入全量校验：2395 场、133 题、28 种模型组合、856 条独立轨迹、
6616 个对战轮次、814 个去重文件；排除 914 场规则判定。记录 24 个唯一运行轮次的
空回复、1 份文本产物脱敏副本。这些数字来自此次输入，后续以实际 manifest 为准。

完整导出包已核验：2395 个唯一工单 ID 与独立索引逐行对应，5945 处文件引用全部存在且
大小一致，ZIP 的 815 个成员通过 CRC 检查且不含 judge 对齐索引。查看器 53 项测试通过。
尚未在外部新页面执行导入或配置在线文件服务。
