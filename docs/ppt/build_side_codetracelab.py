"""Build a STANDALONE 2-slide deck for 支线四 CodeTraceLab, in the same style as the defense deck.

Does NOT open or modify any existing deck. Refuses to overwrite an existing output.
Usage: python build_side_codetracelab.py [output.pptx]
"""
import sys
from pathlib import Path

here = Path(__file__).parent
dst = Path(sys.argv[1]) if len(sys.argv) > 1 else here / "支线_CodeTraceLab.pptx"
if dst.exists():
    sys.exit(f"拒绝覆盖已存在的文件：{dst}")

build = (here / "build_defense_pptx.py").read_text(encoding="utf-8")
g: dict = {}
exec(build.split("# ---------------------------------------------------------------- 1 Title")[0], g)
prs = g["prs"]
C, text, box, chip, card, bullets = (g[k] for k in ("C", "text", "box", "chip", "card", "bullets"))
PP_ALIGN, MSO_ANCHOR = g["PP_ALIGN"], g["MSO_ANCHOR"]
new_slide, flow_row = g["new_slide"], g["flow_row"]
SEC = "支线工作"

# ---------------------------------------------------------------- 支线四（上）背景 / 用处 / 方案
s1 = new_slide("支线四：CodeTraceLab · Code Agent 数据流水线",
               "把 GitHub 上真实合并的 PR，还原成可执行、可验证、无泄漏的代码修复任务，服务 SFT / RL / 评测", SEC)

card(s1, 0.55, 1.5, 4.0, 2.55, None, "背景", C["blue"])
bullets(s1, 0.75, 2.25, 3.65, 1.8, [
    "Code Agent 训练和评测需要大量“真实缺陷 + 可执行验证”的任务",
    "一个 patch 加一个 issue 标题远远不够：要能复现修复前状态、观察到测试失败、确认修复后通过",
    "人工构造成本高，模型编造的缺陷不真实",
], size=12, space_after=4)

card(s1, 0.55, 4.25, 4.0, 2.6, None, "用处", C["green"])
bullets(s1, 0.75, 5.0, 3.65, 1.85, [
    ("SFT / RL：", "可执行任务池 + 隐藏的真实修复作为验证器"),
    ("评测：", "统一 JSONL，可接 OpenHands 等 Agent rollout"),
    ("审计：", "原始证据、运行日志、状态全部入库，可回溯可重跑"),
], size=12, accent=C["green"], space_after=4)

card(s1, 4.75, 1.5, 8.05, 5.35, None, "技术方案：八个阶段，只有真实执行通过的任务才进入下一步", C["purple"])
stages = [
    ("01 仓库筛选", "活跃度 · 软件真实性 · 依赖风险 · PR 产量"),
    ("02 冻结证据", "PR / commit / issue 固化 + 校验值"),
    ("03 还原任务", "base commit；拆分测试 patch 与真实修复"),
    ("04 环境探测", "版本感知安装；下载→安装→导入→发现测试"),
    ("05 Gold 验证", "修复前 FAIL → 修复后 PASS（F2P）+ 回归 P2P"),
    ("06 渐进扩容", "Gold10 → 25 → 55 门槛；补 P2P 回归"),
    ("07 清洗去污染", "删提交链接 / 哈希；与评测集查重；难度标注"),
    ("08 标准导出", "可见 / 隐藏字段分离；SFT·RL·评测格式；SQLite 状态"),
]
for i, (t, d) in enumerate(stages):
    col, row = i % 2, i // 2
    x = 4.95 + col * 3.85
    y = 2.3 + row * 0.98
    box(s1, x, y, 3.7, 0.82, C["lpurple"], line=C["line"], radius=0.15)
    text(s1, x + 0.15, y + 0.04, 3.45, 0.35, t, size=13, bold=True, color=C["purple"])
    text(s1, x + 0.15, y + 0.38, 3.45, 0.42, d, size=10.5, color=C["gray"])
chip(s1, 4.95, 6.25, 7.6, 0.45,
     "执行环境：Docker / E2B 隔离沙箱 · Repo Profile 适配 Django / SymPy / SQLFluff 等",
     C["lblue"], C["blue"], size=11.5)

# ---------------------------------------------------------------- 支线四（下）结果
s2 = new_slide("支线四：CodeTraceLab · 结果与配套",
               "用真实执行数据校准产能假设：候选数量 ≠ 环境可用 ≠ 严格验证通过", SEC)

card(s2, 0.55, 1.5, 6.25, 3.55, None, "R100 漏斗（2026.07）", C["orange"])
funnel = [("100", "候选 Repo"), ("65", "Environment Ready"), ("586", "可运行 Gold10 任务"),
          ("157", "严格验证通过"), ("4 → 2 → 1", "Gold10 / 25 / 55 Green Repo"), ("50 + 3", "正式交付 + reserve")]
for i, (n, lab) in enumerate(funnel):
    col, row = i % 3, i // 3
    x = 0.75 + col * 2.0
    y = 2.3 + row * 1.35
    box(s2, x, y, 1.85, 1.15, C["lorange"] if i < 5 else C["white"], line=C["line"], radius=0.15)
    text(s2, x, y + 0.08, 1.85, 0.55, n, size=20 if len(n) < 6 else 16, bold=True,
         color=C["red"] if i == 5 else C["orange"], align=PP_ALIGN.CENTER)
    text(s2, x + 0.05, y + 0.65, 1.75, 0.45, lab, size=10.5, color=C["gray"], align=PP_ALIGN.CENTER)

card(s2, 7.0, 1.5, 5.8, 3.55, None, "Django390：历史数据改造为 RL 任务池", C["blue"])
text(s2, 7.2, 2.3, 2.6, 0.6, "390 / 390", size=28, bold=True, color=C["blue"])
text(s2, 7.2, 2.95, 2.6, 0.4, "Gold Before/After 全部通过", size=11, color=C["gray"])
text(s2, 9.95, 2.3, 2.7, 0.6, "98.72%", size=28, bold=True, color=C["blue"])
text(s2, 9.95, 2.95, 2.7, 0.4, "E2B 首轮成功率（385/390）", size=11, color=C["gray"])
bullets(s2, 7.2, 3.5, 5.45, 1.5, [
    "失败 5 条：4 条测试目标噪声修复 + 1 条网络重置重试",
    "349 条进主训练池，41 条按难度进人工复核池",
    "全量 E2B 并发验证约 448 秒",
], size=11.5, space_after=3)

card(s2, 0.55, 5.25, 12.25, 1.6, None, "配套与原则", C["green"])
bullets(s2, 0.75, 5.95, 5.9, 0.9, [
    ("可视化：", "数据质量 / Repo Observatory、OpenHands 双轨迹对比"),
    ("Rollout：", "OpenHands 三种后端，导出轨迹与模型 patch"),
], size=11.5, accent=C["green"], space_after=3)
bullets(s2, 6.85, 5.95, 5.85, 0.9, [
    ("真实执行优先：", "静态规则和 LLM 只用于筛候选，不能代替运行测试"),
    ("状态不越级：", "环境可用 ≠ 执行有效 ≠ 可用于训练"),
], size=11.5, accent=C["green"], space_after=3)

for sl in prs.slides:
    for sh in sl.shapes:
        if sh.name == "page_no":
            sh.text_frame.paragraphs[0].runs[0].text = ""
prs.save(str(dst))
print("saved", dst, len(prs.slides))
