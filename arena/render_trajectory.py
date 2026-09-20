#!/usr/bin/env python
# encoding: utf-8
"""Stage 2：把 sandbox_trajectory.v1 渲染成裁判 prompt 的六个占位符。

裁判模板 prompts/judge_traj_pair_v1_with_criteria.md 要六样东西：
    {criteria} {query} {trajectory_a} {workspace_a} {trajectory_b} {workspace_b}
本模块负责全部六个。run_arena.py 只管配对、调用、归档。

三条硬规则（config.json 的 render._truncate_note）：
  1. 确定性 —— 同一轨迹渲染两次逐字节相同。所有 dict 遍历 sort_keys，不带时间戳。
  2. A/B 对称截断 —— 截断额度按「一场对战」统一挑选，不是各渲染各的。
     所以对外的入口是 render_pair()，单边的 render_trajectory() 只是它的零件。
  3. 总预算 trajectory_total_budget_chars，超了按轮次均摊压缩，不允许丢掉整轮。

用法
  # 确定性自检 + 全量体检
  python arena/render_trajectory.py --selftest
  # 看一条渲染出来长什么样
  python arena/render_trajectory.py --show tooluse_research_data_cleaning_analysis_viz_multiturn_066_zh
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import zipfile
from pathlib import Path
from typing import Any, Iterable
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "trajectory_viewer"))

from comparison import _turn_evidence  # noqa: E402
from run_bundle import RunBundle, as_dict, as_list  # noqa: E402

DEFAULT_CONFIG = ROOT / "arena" / "config.json"
DEFAULT_TASKS = ROOT / "data" / "14_final" / "tasks_with_rubrics.jsonl"
DEFAULT_TRAJECTORY_DIR = ROOT / "data" / "14_final" / "trajectories"

# 工作区段的预算：总预算的 20%。实测 138 条已有轨迹文本产物中位 8419 字节、
# 最大 35303，12000 字符在绝大多数任务上根本不触发截断。
WORKSPACE_BUDGET_RATIO = 0.20

# 截断额度的候选阶梯。render_pair 从大到小试，取第一个让 A、B 双方都进预算的。
# 双方共用同一个额度是 A/B 对称的全部含义 —— 绝不允许 A 全文而 B 被截。
TOOL_IO_LADDER = (1500, 1000, 700, 500, 350, 240, 160, 100, 60)
TEXT_FILE_LADDER = (12000, 8000, 5000, 3000, 2000, 1200, 700, 400, 200)

NO_ARTIFACTS = "（模型未在工作区产生任何文件）"

# 纯路径规则，不含任何「重要性」判断 —— 一旦按重要性挑，就是在裁判前面插了
# 一个不可审计的筛选器，而且 A/B 可能挑出不同维度的文件，对称性就没了。
NOISE_DIRS = ("__pycache__", ".git", "node_modules", ".ipynb_checkpoints", ".pytest_cache")
NOISE_SUFFIXES = (".pyc", ".pyo", ".DS_Store")

TEXT_SUFFIXES = {
    ".md", ".txt", ".py", ".html", ".htm", ".svg", ".csv", ".tsv", ".json",
    ".sql", ".css", ".js", ".ts", ".jsx", ".tsx", ".yaml", ".yml", ".xml",
    ".m", ".r", ".sh", ".bash", ".ini", ".toml", ".cfg", ".conf", ".log",
    ".tex", ".c", ".h", ".cpp", ".java", ".go", ".rs", ".rb", ".php",
}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
OFFICE_SUFFIXES = {".docx", ".pptx", ".xlsx"}


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def load_config(path: Path = DEFAULT_CONFIG) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def truncate_middle(text: str, limit: int) -> str:
    """首尾保留、中间省略，留可见标记。

    裁判 prompt 第 19 行已经教过它「截断是渲染行为不是 Agent 缺陷」，
    所以标记必须显眼且措辞固定。
    """
    if limit <= 0 or len(text) <= limit:
        return text
    head = max(1, limit * 2 // 3)
    tail = max(1, limit - head)
    dropped = len(text) - head - tail
    return f"{text[:head]}\n…[已截断 {dropped} 字符]…\n{text[-tail:]}"


def _as_text(value: Any) -> str:
    """工具的 input/output 可能是 dict/list/str。序列化必须 sort_keys，否则不确定。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=1)


def load_bundle(path: Path, *, project_root: Path = ROOT) -> RunBundle:
    record = json.loads(path.read_text(encoding="utf-8"))
    return RunBundle(
        run_id=path.name.split(".trajectory.json")[0],
        record=record,
        summary={},
        source_path=path,
        project_root=project_root,
    )


def load_tasks(path: Path = DEFAULT_TASKS) -> dict[str, dict[str, Any]]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return {row["task_id"]: row for row in rows}


# ---------------------------------------------------------------------------
# {query} —— 全轮题面 + 显式标注哪些文件是任务自带
# ---------------------------------------------------------------------------

def build_turn_user_message(turn: dict[str, Any]) -> str:
    """逐字复刻 sandbox-image/run_task_eval.py:561 的同名函数。

    这套 harness 没有用户模拟器，题面是原样发给 agent 的，所以 query 必须与
    agent 真正收到的文本一字不差。这里刻意复制而不是 import —— run_task_eval.py
    第 48 行会连带加载 create_eval_sandbox.py，要 dotenv，arena 环境里没装。
    改动那边就要同步改这里，两处已互相注明。
    """
    message = turn["user_message"]
    attachments = turn.get("attachments") or []
    if not attachments:
        return message
    attachment_lines = "\n".join(f"- {path}" for path in attachments)
    return f"{message}\n\n本轮附件已放在工作区，请先读取附件内容再回答：\n{attachment_lines}"


def render_query(task: dict[str, Any]) -> str:
    turns = [t for t in as_list(task.get("turns")) if isinstance(t, dict)]
    lines = [f"本任务共 {len(turns)} 轮。"]

    # 这行是必需的：它和「工作区段只取 artifacts 不取 snapshot」是同一件事的两面 ——
    # 不让裁判把任务白送的输入文件当成 Agent 的成果。
    initial = sorted(
        str(item.get("path"))
        for item in as_list(task.get("workspace_files"))
        if isinstance(item, dict) and item.get("path")
    )
    if initial:
        lines.append(f"初始工作区文件（任务自带，非 Agent 产出）：{'、'.join(initial)}")
    else:
        lines.append("初始工作区为空，所有文件都应由 Agent 产出。")

    for turn in turns:
        lines.append("")
        lines.append(f"【第 {int(turn.get('idx') or 0)} 轮 用户说】")
        lines.append(build_turn_user_message(turn))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# {criteria} —— 只发 checkpoints[].question，按轮分组
# ---------------------------------------------------------------------------

def render_criteria(task: dict[str, Any]) -> str:
    """只发判据本身。

    yes_when / no_when / unknown_when / dimension / review_flags 一律不发
    （config.judge._criteria_note）。多发就是换了 prompt 口径：裁判会退化成
    逐条打勾，而这是 Arena 相对比较，不是绝对评分。
    """
    rubrics = as_dict(task.get("rubrics"))
    turns = [t for t in as_list(rubrics.get("turns")) if isinstance(t, dict)]
    if not turns:
        raise ValueError(f"{task.get('task_id')} 缺 rubrics.turns")

    lines = [f"本任务共 {len(turns)} 轮，请逐轮对照以下标准，再给出整体结论。"]
    for pos, turn in enumerate(turns, start=1):
        idx = int(turn.get("turn_index") or pos)
        lines.append("")
        lines.append(f"【第 {idx} 轮】")
        checkpoints = [c for c in as_list(turn.get("checkpoints")) if isinstance(c, dict)]
        if not checkpoints:
            raise ValueError(f"{task.get('task_id')} 第 {idx} 轮没有 checkpoint")
        for n, cp in enumerate(checkpoints, start=1):
            question = str(cp.get("question") or "").strip()
            if not question:
                raise ValueError(f"{task.get('task_id')} 第 {idx} 轮第 {n} 条 question 为空")
            lines.append(f"{n}. {question}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# {trajectory_*}
# ---------------------------------------------------------------------------

def _assistant_full(turn_log: dict[str, Any]) -> str:
    """拼接全部 assistant_text。

    刻意不用 comparison.py::_assistant_reply —— 它只取最后一段，而模型经常
    把表格/结论放在中间段，只取最后一段会把成果丢掉，直接影响判分。
    """
    chunks = [str(item).strip() for item in as_list(turn_log.get("assistant_text"))]
    return "\n\n".join(chunk for chunk in chunks if chunk)


def render_trajectory(bundle: RunBundle, *, tool_io_limit: int = 0, turn_block_limit: int = 0) -> str:
    """单边渲染。纯函数，同样入参必然同样输出。

    只渲染用户感知得到的两样东西：Agent 每轮说了什么、工作区多了/改了/少了什么文件。

    **刻意不渲染工具调用**（工具名、title、input、output、error、调用次数）——
    这是一把「用户体感」的尺子，用户看不见 Agent 在后台调了几次 bash、
    在哪一次工具上收的尾，也不该因为这个被评价。之前渲染过工具段，
    实测占掉 57~81% 的篇幅，把预算挤爆后反过来逼着压缩真正该看的内容。
    `tool_io_limit` 保留只为兼容调用方签名，已无作用。

    代价要记账：裁判因此**无法核对「调了工具却没进展」这类过程缺陷**，
    也无法用「声称读了附件但没调读取工具」来查幻觉。幻觉只能靠
    [工作区变更] 对质「声称存了 result.xlsx 但文件不存在」这一类。
    判分模板 prompts/judge_traj_pair_v1_with_criteria.md 已同步改掉相关条款。
    """
    turn_ids = sorted({int(t.get("idx") or 0) for t in bundle.turns if t.get("idx")})
    if not turn_ids:
        turn_ids = sorted({int(t.get("idx") or 0) for t in bundle.turn_logs if t.get("idx")})

    blocks: list[str] = []
    for idx in turn_ids:
        log = bundle.turn_log(idx)
        lines = [f"### 第 {idx} 轮"]

        if not log:
            # 多轮任务被中途掐断时，后面的轮次没有 turn_log。必须显式说明，
            # 留空会让裁判以为是渲染漏了，而这恰恰是判负的关键证据。
            lines.append("[未执行] 本轮没有运行记录（上一轮超时或失败后中止）。")
            blocks.append("\n".join(lines))
            continue

        assistant = _assistant_full(log)
        lines.append(f"[助手] {assistant if assistant else '（本轮无文本输出）'}")

        changes = _turn_evidence(bundle, idx)["changes"]
        if changes:
            label = {"created": "新增", "modified": "修改", "deleted": "删除"}
            rendered = " / ".join(f"{label[c['status']]} {c['path']}" for c in changes)
            lines.append(f"[工作区变更] {rendered}")
        else:
            lines.append("[工作区变更] 无")

        block = "\n".join(lines)
        if turn_block_limit:
            block = truncate_middle(block, turn_block_limit)
        blocks.append(block)

    status = str(bundle.record.get("run_status") or "unknown")
    header = f"（运行状态：{status}，共 {len(turn_ids)} 轮）"
    return header + "\n\n" + "\n\n".join(blocks)


# ---------------------------------------------------------------------------
# {workspace_*}
# ---------------------------------------------------------------------------

def _is_noise(rel: str) -> bool:
    parts = rel.replace("\\", "/").split("/")
    if any(part in NOISE_DIRS for part in parts):
        return True
    return rel.endswith(NOISE_SUFFIXES)


def _png_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def _gif_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 10 or data[:6] not in (b"GIF87a", b"GIF89a"):
        return None
    width, height = struct.unpack("<HH", data[6:10])
    return width, height


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        # SOF0-SOF15，排除 DHT(C4)/JPG(C8)/DAC(CC) 三个非 SOF
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return width, height
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        (seg_len,) = struct.unpack(">H", data[i + 2:i + 4])
        i += 2 + seg_len
    return None


def _image_card(rel: str, data: bytes) -> str:
    """图片给元数据卡片。

    裁判是纯文本管线，看不到像素。但尺寸和宽高比往往就是判据本身：
    test30k_realuser_multiturn_023_zh 要求 21:9，产物 4620×1980 = 2.33:1，
    正是靠这个数才判出模型真做到了要求。
    """
    size = _png_size(data) or _jpeg_size(data) or _gif_size(data)
    if not size:
        return f"图片文件，{len(data)} 字节（无法解析尺寸）"
    width, height = size
    ratio = width / height if height else 0.0
    return f"图片，{width}×{height}，宽高比 {ratio:.2f}:1，{len(data)} 字节"


def _zip_names(zf: zipfile.ZipFile) -> dict[str, str]:
    """把 zip 条目名归一成正斜杠。

    05 那 17 个 docx 的条目名用的是反斜杠（`word\\document.xml`），
    直接 zf.read("word/document.xml") 会 KeyError。必须遍历 namelist 做映射。
    """
    return {name.replace("\\", "/"): name for name in zf.namelist()}


def _xml_texts(blob: bytes, localname: str) -> list[str]:
    try:
        root = ElementTree.fromstring(blob)
    except ElementTree.ParseError:
        return []
    return [
        node.text
        for node in root.iter()
        if node.tag.rsplit("}", 1)[-1] == localname and node.text
    ]


def _office_text(rel: str, data: bytes, path: Path) -> str:
    """docx/pptx/xlsx 本质是 zip，用标准库抽文本。

    宿主机两个 conda 环境里 python-docx / python-pptx / openpyxl 全都没有，
    且用户此前明确拒绝在宿主机装解析库 —— 所以这里只用 zipfile + ElementTree。
    """
    suffix = path.suffix.lower()
    try:
        with zipfile.ZipFile(path) as zf:
            names = _zip_names(zf)
            if suffix == ".docx":
                key = names.get("word/document.xml")
                if not key:
                    return "（docx 缺 word/document.xml，可能不是合法 Office 文件）"
                return "\n".join(_xml_texts(zf.read(key), "t"))
            if suffix == ".pptx":
                slides = sorted(k for k in names if k.startswith("ppt/slides/slide") and k.endswith(".xml"))
                out = []
                for n, key in enumerate(slides, start=1):
                    texts = _xml_texts(zf.read(names[key]), "t")
                    out.append(f"--- 第 {n} 页 ---\n" + "\n".join(texts))
                return f"共 {len(slides)} 页\n" + "\n".join(out)
            # xlsx：共享字符串表 + 工作表名
            sheets = _xml_texts(zf.read(names["xl/workbook.xml"]), "sheet") if "xl/workbook.xml" in names else []
            shared = _xml_texts(zf.read(names["xl/sharedStrings.xml"]), "t") if "xl/sharedStrings.xml" in names else []
            sheet_count = sum(1 for k in names if k.startswith("xl/worksheets/sheet") and k.endswith(".xml"))
            return f"共 {sheet_count} 个工作表，单元格文本 {len(shared)} 条\n" + "\n".join(shared)
    except (zipfile.BadZipFile, KeyError, OSError) as exc:
        return f"（Office 文件解析失败：{type(exc).__name__}）"


def _csv_text(text: str) -> str:
    """CSV 给头尾 + 规模。中间几千行原样贴没有信息量还吃预算。"""
    lines = text.splitlines()
    cols = len(lines[0].split(",")) if lines else 0
    body = lines if len(lines) <= 25 else lines[:20] + [f"…[中间省略 {len(lines) - 25} 行]…"] + lines[-5:]
    return f"共 {len(lines)} 行 × 约 {cols} 列\n" + "\n".join(body)


def _file_body(rel: str, path: Path) -> str:
    if not path.is_file():
        return "（文件已不在磁盘上，无法读取内容）"
    data = path.read_bytes()
    suffix = path.suffix.lower()

    if suffix in IMAGE_SUFFIXES:
        return _image_card(rel, data)
    if suffix in OFFICE_SUFFIXES:
        return _office_text(rel, data, path)
    if suffix == ".pdf":
        # 宿主机没有任何 PDF 库，且用户拒绝安装。实测 138 条轨迹的产物里
        # 0 个 PDF（PDF 只出现在输入附件侧），所以这条分支目前不该被走到。
        return f"（PDF 文件，{len(data)} 字节。宿主机未安装 PDF 解析库，只能报告存在性）"

    if suffix in TEXT_SUFFIXES:
        text = data.decode("utf-8", errors="replace")
        return _csv_text(text) if suffix in (".csv", ".tsv") else text

    # 扩展名不认识时嗅探：能 UTF-8 解出来且控制字符很少，就当文本。
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return f"二进制文件，{len(data)} 字节"
    ctrl = sum(1 for ch in text if ord(ch) < 9 or 13 < ord(ch) < 32)
    if text and ctrl / len(text) > 0.01:
        return f"二进制文件，{len(data)} 字节"
    return text


def workspace_entries(bundle: RunBundle) -> list[tuple[str, str, Path]]:
    """返回 [(项目相对路径, 新增/修改, 宿主机绝对路径)]，按路径排序。

    取顶层 artifacts 而不是 workspace_snapshot —— snapshot 是「该轮结束时整个
    工作区」，含任务自带的输入文件；把它当成果发给裁判等于送分。artifacts
    只含模型新建/改过的文件，正是裁判要判的东西。
    """
    artifacts = as_dict(bundle.record.get("artifacts"))
    diff = as_dict(bundle.record.get("workspace_diff"))
    modified = {str(p) for p in as_list(diff.get("modified"))}
    rows = []
    for rel in sorted(artifacts):
        if _is_noise(rel):
            continue
        status = "修改" if rel in modified else "新增"
        rows.append((rel, status, bundle.project_root / str(artifacts[rel])))
    return rows


def render_workspace(bundle: RunBundle, *, file_limit: int = 0) -> str:
    """最终工作区状态：**只列文件清单，不放文件内容**。

    同样是「用户体感」口径下的取舍：用户感知到的是「东西有没有出现」，
    不是逐字校对 csv 里的第 37 行对不对。文件内容曾经全量 inline（文本全文、
    CSV 头尾、PNG 尺寸卡片），现已去掉。

    代价要记账：裁判因此**判不了产出物的内容质量**——两边都写出了
    report.md，谁写得对、谁是空壳，从这里看不出来，只能靠 [助手] 段里
    Agent 自己的陈述推断。`file_limit` 保留只为兼容调用方签名，已无作用。

    下面的 _file_body / _image_card / _csv_text / _office_text / _png_size 等
    一整组解析函数因此**当前无人调用**，保留是为了日后若要恢复内容渲染
    不必重写（本仓库不在 git 下，删了没法找回）。
    """
    rows = workspace_entries(bundle)
    diff = as_dict(bundle.record.get("workspace_diff"))
    deleted = sorted(str(p) for p in as_list(diff.get("deleted")) if not _is_noise(str(p)))

    if not rows and not deleted:
        return NO_ARTIFACTS

    lines = [f"Agent 共产出 {len(rows)} 个文件："]
    for rel, status, path in rows:
        size = path.stat().st_size if path.is_file() else 0
        lines.append(f"  [{status}] {rel}（{size} 字节）")
    if deleted:
        lines.append(f"  [删除] {'、'.join(deleted)}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 对战级渲染：A/B 共用同一套截断额度
# ---------------------------------------------------------------------------

def _pick_limit(ladder: Iterable[int], budget: int, render: Any) -> tuple[int, str, str]:
    """从大到小试额度，取第一个让 A、B 双方都进预算的。

    共用额度是 A/B 对称的全部含义。如果各自按需截断，内容多的那一方会被截得
    更狠，裁判读到的「完整度」差异就成了渲染产物而不是模型差异。
    """
    limits = list(ladder)
    for limit in limits:
        left, right = render(limit)
        if max(len(left), len(right)) <= budget:
            return limit, left, right
    limit = limits[-1]
    left, right = render(limit)
    return limit, left, right


def render_pair(
    bundle_a: RunBundle,
    bundle_b: RunBundle,
    *,
    config: dict[str, Any],
) -> dict[str, Any]:
    render_cfg = as_dict(config.get("render"))
    total_budget = int(render_cfg.get("trajectory_total_budget_chars") or 60000)
    max_tool_io = int(render_cfg.get("tool_io_truncate_chars") or 1500)
    ws_budget = int(total_budget * WORKSPACE_BUDGET_RATIO)
    traj_budget = total_budget - ws_budget

    tool_ladder = [x for x in TOOL_IO_LADDER if x <= max_tool_io] or [max_tool_io]
    tool_limit, traj_a, traj_b = _pick_limit(
        tool_ladder,
        traj_budget,
        lambda limit: (
            render_trajectory(bundle_a, tool_io_limit=limit),
            render_trajectory(bundle_b, tool_io_limit=limit),
        ),
    )

    # 工具 io 压到最小仍超预算 —— 说明是助手文本或轮数撑爆的。
    # 按轮均摊压缩，绝不砍掉尾部轮次（尾轮往往正是任务完成与否的关键证据）。
    if max(len(traj_a), len(traj_b)) > traj_budget:
        turns = max(len(bundle_a.turns), len(bundle_b.turns), 1)
        block_limit = max(400, traj_budget // turns - 200)
        traj_a = render_trajectory(bundle_a, tool_io_limit=tool_limit, turn_block_limit=block_limit)
        traj_b = render_trajectory(bundle_b, tool_io_limit=tool_limit, turn_block_limit=block_limit)

    file_limit, ws_a, ws_b = _pick_limit(
        TEXT_FILE_LADDER,
        ws_budget,
        lambda limit: (
            render_workspace(bundle_a, file_limit=limit),
            render_workspace(bundle_b, file_limit=limit),
        ),
    )

    return {
        "trajectory_a": traj_a,
        "trajectory_b": traj_b,
        "workspace_a": ws_a,
        "workspace_b": ws_b,
        "render_meta": {
            "tool_io_limit": tool_limit,
            "file_limit": file_limit,
            "trajectory_budget": traj_budget,
            "workspace_budget": ws_budget,
            "chars": {
                "trajectory_a": len(traj_a), "trajectory_b": len(traj_b),
                "workspace_a": len(ws_a), "workspace_b": len(ws_b),
            },
        },
    }


# ---------------------------------------------------------------------------
# prompt 填充
# ---------------------------------------------------------------------------

PLACEHOLDERS = ("criteria", "query", "trajectory_a", "workspace_a", "trajectory_b", "workspace_b")


def fill_prompt(template: str, parts: dict[str, str]) -> str:
    """逐个占位符 str.replace。

    绝不能用 str.format —— 模板 :53-56 的输出格式示例里有裸 { }，format 会炸。
    """
    out = template
    for key in PLACEHOLDERS:
        if key not in parts:
            raise KeyError(f"缺占位符内容: {key}")
        out = out.replace("{" + key + "}", parts[key])
    leftover = [k for k in PLACEHOLDERS if "{" + k + "}" in out]
    if leftover:
        raise ValueError(f"填充后仍有占位符残留: {leftover}")
    return out


def build_payload(
    bundle_a: RunBundle,
    bundle_b: RunBundle,
    task: dict[str, Any],
    *,
    config: dict[str, Any],
    template: str,
) -> dict[str, Any]:
    rendered = render_pair(bundle_a, bundle_b, config=config)
    parts = {
        "criteria": render_criteria(task),
        "query": render_query(task),
        "trajectory_a": rendered["trajectory_a"],
        "workspace_a": rendered["workspace_a"],
        "trajectory_b": rendered["trajectory_b"],
        "workspace_b": rendered["workspace_b"],
    }
    return {
        "task_id": task["task_id"],
        "prompt": fill_prompt(template, parts),
        "parts": parts,
        "render_meta": rendered["render_meta"],
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _iter_trajectories(directory: Path) -> list[Path]:
    return sorted(directory.glob("*.trajectory.json"))


def cmd_selftest(args: argparse.Namespace) -> int:
    config = load_config(Path(args.config))
    tasks = load_tasks(Path(args.tasks))
    paths = _iter_trajectories(Path(args.trajectory_dir))
    if not paths:
        print(f"❌ {args.trajectory_dir} 下没有 .trajectory.json")
        return 1

    render_cfg = as_dict(config.get("render"))
    budget = int(render_cfg.get("trajectory_total_budget_chars") or 60000)
    tool_io = int(render_cfg.get("tool_io_truncate_chars") or 1500)

    unstable, orphan, no_turnlog = [], [], []
    lengths, ws_lengths, empty_ws = [], [], 0

    for path in paths:
        bundle = load_bundle(path)
        if not bundle.record.get("turn_logs"):
            no_turnlog.append(path.name)
            continue
        if bundle.task_id not in tasks:
            orphan.append(bundle.task_id)

        first = render_trajectory(bundle, tool_io_limit=tool_io)
        second = render_trajectory(bundle, tool_io_limit=tool_io)
        ws_first = render_workspace(bundle, file_limit=TEXT_FILE_LADDER[0])
        ws_second = render_workspace(bundle, file_limit=TEXT_FILE_LADDER[0])
        if hashlib.sha256(first.encode()).hexdigest() != hashlib.sha256(second.encode()).hexdigest():
            unstable.append(f"{path.name}(trajectory)")
        if hashlib.sha256(ws_first.encode()).hexdigest() != hashlib.sha256(ws_second.encode()).hexdigest():
            unstable.append(f"{path.name}(workspace)")

        lengths.append(len(first))
        ws_lengths.append(len(ws_first))
        if ws_first == NO_ARTIFACTS:
            empty_ws += 1

        # 每轮都必须出现在渲染结果里，一轮都不能少
        for turn in bundle.turns:
            marker = f"### 第 {int(turn.get('idx') or 0)} 轮"
            if marker not in first:
                unstable.append(f"{path.name} 丢了 {marker}")

    ok = not unstable
    print(f"扫描 {len(paths)} 条轨迹（跳过 {len(no_turnlog)} 条无 turn_logs 的）")
    print(f"确定性：{'✅ 两次渲染 sha256 全部一致' if ok else '❌ ' + str(len(unstable)) + ' 处不稳定'}")
    for item in unstable[:10]:
        print("   -", item)
    if lengths:
        srt = sorted(lengths)
        print(f"轨迹长度：中位 {srt[len(srt)//2]}  最大 {srt[-1]}  预算 {budget}"
              f"  超预算 {sum(1 for x in lengths if x > budget)} 条")
    if ws_lengths:
        srt = sorted(ws_lengths)
        print(f"工作区段：中位 {srt[len(srt)//2]}  最大 {srt[-1]}  零产物 {empty_ws} 条")
    if orphan:
        print(f"⚠️  {len(orphan)} 条轨迹的 task_id 不在题集里（孤儿，判分时必须剔除）：{orphan[:6]}")
    return 0 if ok else 1


def cmd_show(args: argparse.Namespace) -> int:
    config = load_config(Path(args.config))
    tasks = load_tasks(Path(args.tasks))
    paths = [p for p in _iter_trajectories(Path(args.trajectory_dir)) if p.name.startswith(args.show + "__")]
    if not paths:
        print(f"❌ 找不到 {args.show} 的轨迹")
        return 1
    bundle = load_bundle(paths[0])
    task = tasks.get(bundle.task_id)
    if task is None:
        print(f"❌ {bundle.task_id} 不在 {args.tasks} 里")
        return 1

    print("=" * 78, "\n【criteria】\n", render_criteria(task), sep="")
    print("=" * 78, "\n【query】\n", render_query(task), sep="")
    rendered = render_pair(bundle, bundle, config=config)
    print("=" * 78, "\n【trajectory】\n", rendered["trajectory_a"], sep="")
    print("=" * 78, "\n【workspace】\n", rendered["workspace_a"], sep="")
    print("=" * 78)
    print(json.dumps(rendered["render_meta"], ensure_ascii=False, indent=1))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage 2：轨迹 → 裁判 prompt 的六个占位符")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--tasks", default=str(DEFAULT_TASKS))
    parser.add_argument("--trajectory-dir", default=str(DEFAULT_TRAJECTORY_DIR))
    parser.add_argument("--selftest", action="store_true", help="确定性自检 + 全量体检")
    parser.add_argument("--show", metavar="TASK_ID", help="打印某条任务渲染后的六段文本")
    args = parser.parse_args()

    if args.show:
        return cmd_show(args)
    if args.selftest:
        return cmd_selftest(args)
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
