"""Build the Agent 体感评测 defense deck (editable python-pptx shapes)."""
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE, MSO_CONNECTOR
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.oxml.ns import qn
from lxml import etree

FONT = "PingFang SC"
C = {
    "bg": RGBColor(0xF6, 0xF8, 0xFC), "ink": RGBColor(0x1F, 0x2A, 0x44), "gray": RGBColor(0x5F, 0x6B, 0x7E),
    "line": RGBColor(0xD9, 0xDF, 0xEA), "white": RGBColor(0xFF, 0xFF, 0xFF),
    "blue": RGBColor(0x2F, 0x5D, 0xA8), "lblue": RGBColor(0xE6, 0xEE, 0xFA),
    "purple": RGBColor(0x6B, 0x4F, 0xBB), "lpurple": RGBColor(0xEF, 0xEB, 0xFA),
    "orange": RGBColor(0xB5, 0x62, 0x2A), "lorange": RGBColor(0xFC, 0xEC, 0xDF),
    "green": RGBColor(0x2E, 0x7D, 0x5B), "lgreen": RGBColor(0xE3, 0xF3, 0xEB),
    "red": RGBColor(0xB4, 0x3C, 0x3C),
}

prs = Presentation()
prs.slide_width = Inches(13.333)
prs.slide_height = Inches(7.5)
BLANK = prs.slide_layouts[6]


def _font(run, size, color, bold):
    f = run.font
    f.size = Pt(size)
    f.bold = bold
    f.color.rgb = color
    f.name = FONT
    rpr = run._r.get_or_add_rPr()
    for tag in ("a:ea", "a:cs"):
        el = rpr.find(qn(tag))
        if el is None:
            el = etree.SubElement(rpr, qn(tag))
        el.set("typeface", FONT)


def text(slide, x, y, w, h, paras, size=14, color=None, bold=False, align=PP_ALIGN.LEFT,
         anchor=MSO_ANCHOR.TOP, spacing=1.15, space_after=4):
    """paras: str | list of (str | list of (text, {size,color,bold}))."""
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = Inches(0.04)
    tf.margin_top = tf.margin_bottom = Inches(0.02)
    tf.vertical_anchor = anchor
    if isinstance(paras, str):
        paras = [paras]
    for i, p in enumerate(paras):
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        para.alignment = align
        para.line_spacing = spacing
        para.space_after = Pt(space_after)
        runs = p if isinstance(p, list) else [(p, {})]
        for t, o in runs:
            r = para.add_run()
            r.text = t
            _font(r, o.get("size", size), o.get("color", color or C["ink"]), o.get("bold", bold))
    return tb


def box(slide, x, y, w, h, fill, line=None, radius=0.12, shape=MSO_SHAPE.ROUNDED_RECTANGLE, dash=False, lw=1):
    s = slide.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
    if shape == MSO_SHAPE.ROUNDED_RECTANGLE:
        s.adjustments[0] = radius
    if fill is None:
        s.fill.background()
    else:
        s.fill.solid()
        s.fill.fore_color.rgb = fill
    if line is None:
        s.line.fill.background()
    else:
        s.line.color.rgb = line
        s.line.width = Pt(lw)
        if dash:
            s.line.dash_style = 7  # dash
    s.shadow.inherit = False
    return s


def chip(slide, x, y, w, h, t, fill, color, size=12, bold=False, line=None, align=PP_ALIGN.CENTER):
    s = box(slide, x, y, w, h, fill, line=line, radius=0.25)
    tf = s.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = Inches(0.06)
    tf.margin_top = tf.margin_bottom = Inches(0.02)
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    lines = t.split("\n")
    for i, ln in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        r = p.add_run()
        r.text = ln
        _font(r, size if i == 0 else size - 2, color, bold if i == 0 else False)
    return s


def arrow(slide, x1, y1, x2, y2, color=None, width=1.75, dash=False):
    c = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2))
    c.line.color.rgb = color or C["gray"]
    c.line.width = Pt(width)
    if dash:
        c.line.dash_style = 7
    ln = c.line._get_or_add_ln()
    tail = etree.SubElement(ln, qn("a:tailEnd"))
    tail.set("type", "triangle")
    tail.set("w", "med")
    tail.set("h", "med")
    return c


def hline(slide, x, y, w, color=None, width=1):
    c = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x), Inches(y), Inches(x + w), Inches(y))
    c.line.color.rgb = color or C["line"]
    c.line.width = Pt(width)


def card(slide, x, y, w, h, num, title, accent, title_size=17):
    box(slide, x, y, w, h, C["white"], line=C["line"], radius=0.05)
    bar = box(slide, x, y, w, 0.07, accent, shape=MSO_SHAPE.RECTANGLE)
    if num:
        chip(slide, x + 0.2, y + 0.2, 0.46, 0.36, num, C["lblue"] if accent == C["blue"] else
             (C["lpurple"] if accent == C["purple"] else C["lorange"]), accent, size=13, bold=True)
        text(slide, x + 0.75, y + 0.17, w - 0.9, 0.42, title, size=title_size, bold=True, anchor=MSO_ANCHOR.MIDDLE)
    else:
        text(slide, x + 0.2, y + 0.17, w - 0.4, 0.42, title, size=title_size, bold=True, color=accent,
             anchor=MSO_ANCHOR.MIDDLE)
    hline(slide, x + 0.2, y + 0.67, w - 0.4)


def new_slide(title, subtitle=None, section=None, page=[0]):
    s = prs.slides.add_slide(BLANK)
    bg = s.background.fill
    bg.solid()
    bg.fore_color.rgb = C["bg"]
    text(s, 0.55, 0.32, 10.5, 0.7, title, size=28, bold=True)
    if subtitle:
        text(s, 0.57, 0.98, 11.5, 0.4, subtitle, size=14, color=C["gray"])
    if section:
        chip(s, 10.6, 0.42, 2.2, 0.42, section, C["lorange"], C["orange"], size=12)
    page[0] += 1
    text(s, 12.3, 7.05, 0.7, 0.3, str(page[0] + 1), size=10, color=C["gray"], align=PP_ALIGN.RIGHT).name = "page_no"
    text(s, 0.55, 7.05, 6, 0.3, "Agent 多轮体感评测体系 · 项目答辩", size=10, color=C["gray"])
    return s


def bullets(slide, x, y, w, h, items, size=14, color=None, bullet="•", accent=None, space_after=8):
    paras = []
    for it in items:
        if isinstance(it, tuple):
            head, body = it
            paras.append([(bullet + " ", {"color": accent or C["blue"], "bold": True}),
                          (head, {"bold": True}), (body, {})])
        else:
            paras.append([(bullet + " ", {"color": accent or C["blue"], "bold": True}), (it, {})])
    return text(slide, x, y, w, h, paras, size=size, color=color, space_after=space_after)


def flow_row(slide, x, y, h, items, fill, color, gap=0.32, size=12, total_w=None, widths=None, arrow_color=None):
    n = len(items)
    if widths is None:
        w = (total_w - gap * (n - 1)) / n
        widths = [w] * n
    cx = x
    for i, (it, w) in enumerate(zip(items, widths)):
        chip(slide, cx, y, w, h, it, fill, color, size=size)
        if i < n - 1:
            arrow(slide, cx + w + 0.04, y + h / 2, cx + w + gap - 0.04, y + h / 2, arrow_color or color, width=1.5)
        cx += w + gap


# ---------------------------------------------------------------- 1 Title
s = prs.slides.add_slide(BLANK)
s.background.fill.solid()
s.background.fill.fore_color.rgb = C["bg"]
box(s, 0, 0, 0.25, 7.5, C["blue"], shape=MSO_SHAPE.RECTANGLE)
text(s, 1.0, 2.2, 11, 1.0, "Agent 多轮体感评测体系", size=44, bold=True)
text(s, 1.0, 3.25, 11, 0.6, "题目准备 · 评测环境 · Agent 机评 · 人评 / 机评榜单", size=22, color=C["blue"])
hline(s, 1.0, 4.1, 5.5, C["line"], 1.5)
text(s, 1.0, 4.3, 11, 1.2, ["项目答辩  |  2026.08 – 2026.11", "被评目标模型：MiniCPM5-15B-A2.5B"],
     size=16, color=C["gray"])

# ---------------------------------------------------------------- 2 Background
s = new_slide("背景与目标", "文本体感只看单条回复，衡量不了 Agent 在真实工作场景中的体感")
card(s, 0.55, 1.6, 6.0, 5.2, None, "要解决的问题", C["blue"])
bullets(s, 0.8, 2.45, 5.6, 2.2, [
    ("场景变了：", "用户让 Agent 多轮执行任务——读附件、写文件、调工具、接受纠正"),
    ("指标失效：", "空回答率、复读率等文本指标不适用于 Agent 轨迹"),
    ("难以比较：", "harness、环境、网络不同，结果就不可比"),
], size=14)
text(s, 0.8, 4.55, 5.6, 0.4, "项目目标", size=15, bold=True, color=C["blue"])
for i, (a, b) in enumerate([("公平比较", "同等条件下比较不同模型的 Agent 体感"),
                            ("结论可解释", "每个胜负都能追溯到题目、轨迹和证据"),
                            ("持续可用", "新模型可增量入榜，出榜单与评测报告")]):
    chip(s, 0.8, 5.0 + i * 0.58, 1.5, 0.46, a, C["lblue"], C["blue"], size=13, bold=True)
    text(s, 2.4, 5.0 + i * 0.58, 4.0, 0.46, b, size=13, anchor=MSO_ANCHOR.MIDDLE)

card(s, 6.85, 1.6, 5.95, 5.2, None, "核心原则：只换大脑", C["orange"])
text(s, 7.1, 2.4, 5.5, 0.4, "同一批对比中固定一切，只改变模型", size=14, color=C["gray"])
fixed = ["沙箱镜像 digest", "Harness（OpenCode）", "系统提示词", "工具集", "多轮用户消息", "上下文上限"]
for i, t in enumerate(fixed):
    chip(s, 7.1 + (i % 2) * 2.75, 2.95 + (i // 2) * 0.62, 2.6, 0.48, t, C["lblue"], C["blue"], size=13)
text(s, 7.1, 4.85, 1.2, 0.4, "固定", size=13, bold=True, color=C["blue"])
arrow(s, 9.82, 4.92, 9.82, 5.35, C["gray"])
chip(s, 7.1, 5.45, 5.35, 0.6, "唯一变量：模型端点 + 模型 ID（运行时切换，无需重建镜像）",
     C["lorange"], C["orange"], size=13, bold=True)
text(s, 7.1, 6.15, 5.4, 0.5, "保证差异来自模型本身，而不是环境或框架", size=12, color=C["gray"])

# ---------------------------------------------------------------- 3 Overall flowchart
s = new_slide("回顾：Agent 体感评测完整流程", "题目准备 → 环境中生成轨迹 → Agent 逐轮机评 → 人评 / 机评两条线生成榜单")
DETAIL_SLIDE = s
TY, TH, CW = 1.5, 3.4, 3.95
xs = [0.45, 4.73, 9.0]
# 01 题目准备
x = xs[0]
card(s, x, TY, CW, TH, "01", "Agent 体感题目准备", C["blue"])
text(s, x + 0.2, TY + 0.78, 3.5, 0.3, "题目来源", size=11, color=C["gray"])
for i, t in enumerate(["标注收集", "线上回流", "开源 Benchmark"]):
    chip(s, x + 0.2 + i * 1.2, TY + 1.08, 1.12 if i < 2 else 1.32, 0.4, t, C["lblue"], C["blue"], size=11)
text(s, x + 0.2, TY + 1.58, 3.6, 0.32, "清洗改写：去重 · 去多模态 · 附件规范化", size=12)
chip(s, x + 0.2, TY + 1.95, 3.55, 0.42, "统一题格式：多轮问题 + 附件 + 期望产物", C["lblue"], C["blue"], size=12)
arrow(s, x + 1.98, TY + 2.4, x + 1.98, TY + 2.58, C["blue"], 1.25)
chip(s, x + 0.2, TY + 2.6, 3.55, 0.42, "每题每轮生成 rubric 检查项", C["lorange"], C["orange"], size=12, bold=True)
text(s, x + 0.2, TY + 3.05, 3.55, 0.3, "生成时只看题目与附件，不看模型回答", size=10.5, color=C["gray"],
     align=PP_ALIGN.CENTER)
# 02 环境
x = xs[1]
card(s, x, TY, CW, TH, "02", "评测环境（OpenCode）", C["blue"])
text(s, x + 0.2, TY + 0.78, 3.5, 0.3, "镜像构建（一次）", size=11, color=C["gray"])
flow_row(s, x + 0.2, TY + 1.08, 0.48, ["OpenCode + 工具链\n依赖构建时冻结", "腾讯云镜像模板"],
         C["lblue"], C["blue"], total_w=3.55, size=11.5, widths=[1.9, 1.33], gap=0.32)
text(s, x + 0.2, TY + 1.66, 3.55, 0.32, "每个模型 × 每道题 → 启动全新 E2B 沙箱", size=12)
text(s, x + 0.2, TY + 2.0, 3.5, 0.3, "多轮执行（每轮）", size=11, color=C["gray"])
flow_row(s, x + 0.2, TY + 2.3, 0.42, ["发问题/附件", "Agent 执行", "存快照"],
         C["lblue"], C["blue"], total_w=3.55, size=11, gap=0.28)
chip(s, x + 0.2, TY + 2.85, 3.55, 0.38, "产出：多轮轨迹 + 逐轮工作区快照", C["lorange"], C["orange"], size=11.5)
# 03 机评
x = xs[2]
card(s, x, TY, CW, TH, "03", "机评：Agent 逐轮查证", C["purple"])
text(s, x + 0.2, TY + 0.78, 3.6, 0.3, "同题 A/B 对战 · 每轮一个独立裁判会话", size=11, color=C["gray"])
for i, lab in enumerate(["A", "B"]):
    yy = TY + 1.08 + i * 0.42
    text(s, x + 0.2, yy, 0.3, 0.36, lab, size=13, bold=True, color=C["blue"], anchor=MSO_ANCHOR.MIDDLE)
    chip(s, x + 0.5, yy + 0.02, 1.3, 0.32, "本轮前", C["lblue"], C["ink"], size=11)
    arrow(s, x + 1.85, yy + 0.18, x + 2.15, yy + 0.18, C["gray"], 1.25)
    chip(s, x + 2.2, yy + 0.02, 1.3, 0.32, "本轮后", C["lblue"], C["ink"], size=11)
chip(s, x + 0.2, TY + 1.98, 3.55, 0.5, "OpenHands 裁判 Agent\nLLM + terminal + file_editor", C["lpurple"],
     C["purple"], size=12.5, bold=True)
flow_row(s, x + 0.2, TY + 2.56, 0.34, ["读文件", "比前后", "核 rubric"], C["lorange"], C["orange"],
         total_w=3.55, size=11, gap=0.26)
text(s, x + 0.2, TY + 2.95, 3.55, 0.4, [[("每条 rubric：", {"bold": True}), ("是 / 否 / 无法判断 + 证据", {})]],
     size=11, align=PP_ALIGN.CENTER)
# arrows between top cards
arrow(s, xs[0] + CW + 0.05, TY + TH / 2, xs[1] - 0.05, TY + TH / 2, C["gray"], 2)
arrow(s, xs[1] + CW + 0.05, TY + TH / 2, xs[2] - 0.05, TY + TH / 2, C["gray"], 2)
# 04 榜单
BY, BH = 5.2, 1.75
box(s, 0.45, BY, 12.5, BH, C["white"], line=C["line"], radius=0.05)
box(s, 0.45, BY, 12.5, 0.07, C["orange"], shape=MSO_SHAPE.RECTANGLE)
chip(s, 0.65, BY + 0.22, 0.46, 0.36, "04", C["lorange"], C["orange"], size=13, bold=True)
text(s, 0.65, BY + 0.65, 1.5, 0.9, ["生成榜单", [("人评 / 机评分池计算", {"size": 10, "color": C["gray"]})]],
     size=16, bold=True)
arrow(s, xs[2] + CW / 2, TY + TH + 0.05, xs[2] + CW / 2, BY - 0.05, C["purple"], 2)
text(s, xs[2] + CW / 2 + 0.1, TY + TH + 0.08, 2.0, 0.3, "逐轮汇总 → 整场四选一", size=10.5, color=C["purple"])
arrow(s, xs[1] + CW / 2, TY + TH + 0.05, xs[1] + CW / 2, BY - 0.05, C["orange"], 2, dash=True)
text(s, xs[1] + CW / 2 + 0.1, TY + TH + 0.08, 2.4, 0.3, "轨迹对局导出为人评工单", size=10.5, color=C["orange"])
lx = 2.2
chip(s, lx, BY + 0.28, 0.75, 0.48, "机评", C["purple"], C["white"], size=13, bold=True)
flow_row(s, lx + 0.95, BY + 0.28, 0.48,
         ["整场对战结果", "同批次/同裁判校验", "BT 拟合 + 95% 区间", "出榜门槛检查", "机评榜单 + 专项指标 + 报告"],
         C["lpurple"], C["purple"], total_w=9.6, size=11.5, widths=[1.55, 1.75, 1.85, 1.45, 2.35], gap=0.16)
chip(s, lx, BY + 1.0, 0.75, 0.48, "人评", C["orange"], C["white"], size=13, bold=True)
flow_row(s, lx + 0.95, BY + 1.0, 0.48,
         ["导出对局工单", "可视化工具逐轮标注", "导入冻结对局", "BT 拟合（分池）", "人评榜单（按任务维度）"],
         C["lorange"], C["orange"], total_w=9.6, size=11.5, widths=[1.55, 1.75, 1.85, 1.45, 2.35], gap=0.16)

# ---------------------------------------------------------------- Section 1: 题目来源
s = new_slide("题目来源：三条渠道", "最终统一为 sandbox_task.v1：多轮问题 + 按轮附件 + 期望交付物", "01 题目准备")
cols = [
    ("标注收集 + 人工改写", C["blue"], ["来源：飞书《Agent 体感题库收集》+ 早期标注题库",
                                    "输入资料移入附件，原问题保留为用户请求",
                                    "题面写明输出文件路径与文件名", "修正附件格式，删除缺素材的无效题"],
     "146 题 · 427 轮 · 161 附件"),
    ("线上 API 请求回流", C["purple"], ["来源：线上真实用户请求日志",
                                     "去多模态 → 精确去重 → MinHash 近似去重",
                                     "多轮对话按前缀去重", "按纯聊天 / Agent 工具类等分类后转题"],
     "43,490 → 7,893 条单轮"),
    ("开源 Benchmark", C["orange"], ["调研 APTBench、MultiChallenge、EQ-Bench 等",
                                   "落地 DuMateBench 并转换题格式",
                                   "去除多模态题；纯图片 PDF 改为带文字层 PDF",
                                   "输出路径统一；评分材料不进沙箱"],
     "200 题（DuMateBench）"),
]
for i, (title, acc, items, num) in enumerate(cols):
    x = 0.55 + i * 4.15
    card(s, x, 1.6, 3.95, 4.6, None, title, acc)
    bullets(s, x + 0.2, 2.45, 3.6, 2.6, items, size=13.5, accent=acc, space_after=9)
    chip(s, x + 0.2, 5.4, 3.55, 0.6, num, C["lblue"] if acc == C["blue"] else
         (C["lpurple"] if acc == C["purple"] else C["lorange"]), acc, size=16, bold=True)
chip(s, 0.55, 6.4, 12.25, 0.5, "后续扩充：263 道新题，已为 15B 新模型生成轨迹", C["white"], C["ink"], size=13,
     line=C["line"])

# ---------------------------------------------------------------- 题目治理 + 漏斗
s = new_slide("题目清洗与治理", "让题目考察的是 Agent 能力，而不是格式问题或环境缺陷", "01 题目准备")
card(s, 0.55, 1.6, 6.2, 5.2, None, "线上回流清洗漏斗", C["purple"])
funnel = [("原始请求", "43,490", 5.6), ("去多模态", "保留 98.8%", 5.3), ("精确去重", "12,391", 3.9),
          ("MinHash 近似去重", "7,893（单轮）", 4.4)]
for i, (a, b, w) in enumerate(funnel):
    y = 2.45 + i * 0.78
    xx = 0.8 + (5.6 - w) / 2
    chip(s, xx, y, w, 0.6, f"{a}   {b}", C["lpurple"] if i < 3 else C["purple"],
         C["purple"] if i < 3 else C["white"], size=13.5, bold=True)
text(s, 0.8, 5.6, 5.7, 1.1, ["多轮对话按前缀去重：2,827 → 1,997（去重率 29.36%）",
                              "教训：曾把 system prompt 拼入去重文本，误删约 6k 条 → 只用用户问题去重"],
     size=12, color=C["gray"])
card(s, 7.0, 1.6, 5.8, 5.2, None, "题目改写与治理", C["blue"])
rows = [("不可解题", "附件缺失、条件不足 → 补附件、改题面"),
        ("格式错误", "扩展名是 docx、内容是纯文本 → 改为真实格式"),
        ("纯图片 PDF", "转为带文字层的 PDF，纯文本模型也能读"),
        ("超出能力", "删除再强的模型也做不了的题（如设计游戏）"),
        ("无效题", "缺少实际素材的题删除，保留原始快照以便追溯")]
for i, (a, b) in enumerate(rows):
    y = 2.45 + i * 0.82
    chip(s, 7.25, y, 1.55, 0.55, a, C["lblue"], C["blue"], size=13, bold=True)
    text(s, 8.95, y, 3.75, 0.55, b, size=13, anchor=MSO_ANCHOR.MIDDLE)

# ---------------------------------------------------------------- Section 2: rubric
s = new_slide("rubric：每题每轮单独生成", "从固定断言改为逐题、逐轮的检查项，提高区分度", "01 题目准备 · rubric")
text(s, 0.6, 1.55, 6, 0.4, "生成流程", size=16, bold=True, color=C["blue"])
flow_row(s, 0.6, 2.0, 0.85, ["输入\n多轮问题 + 附件名", "LLM 生成\n不看任何模型回答", "每轮检查项\n复杂 3–5 / 简单 1–2 条",
                             "人工审阅\n定稿后才用于正式评测"],
         C["lblue"], C["blue"], total_w=12.2, size=14, gap=0.4)
card(s, 0.55, 3.2, 6.0, 3.6, None, "生成原则", C["blue"])
bullets(s, 0.8, 4.0, 5.6, 2.7, [
    ("具体可验：", "拒绝“质量高”“体验好”这类空泛标准"),
    ("原子化：", "一条只判断一个方面"),
    ("不绑定实现：", "不限定工具、文件名、排版，除非用户要求"),
    ("多轮规则：", "只用当前及之前轮的信息；新要求覆盖旧要求"),
    ("可判断：", "每条写明“是 / 否 / 无法判断”的标准"),
], size=13.5, space_after=7)
card(s, 6.8, 3.2, 6.0, 3.6, None, "检查维度（按需选择）", C["orange"])
dims = ["任务完成", "约束遵循", "数值准确", "推理分析", "忠于材料", "方案可行", "上下文一致", "工具使用",
        "格式要求", "交互理解", "安全", "用户体验"]
for i, d in enumerate(dims):
    chip(s, 7.05 + (i % 4) * 1.4, 4.0 + (i // 4) * 0.55, 1.28, 0.42, d,
         C["lorange"] if i else C["orange"], C["orange"] if i else C["white"], size=12, bold=(i == 0))
text(s, 7.05, 5.75, 5.6, 0.9, [[("规模：", {"bold": True}), ("614 题 · 4,458 条 rubric · 67 类题型准则", {"color": C["orange"], "bold": True})],
                               "每轮尽量包含 1 条“任务完成”"], size=13)

# ---------------------------------------------------------------- Section 3: architecture
s = new_slide("评测环境：三层分离架构", "控制、执行、模型分离；密钥不进沙箱，换模型不重建镜像", "02 评测环境")
layers = [("控制面（宿主机）", C["blue"], C["lblue"], ["调度批量任务与并发", "按轮发送用户消息和附件",
                                                  "采集轨迹与工作区快照", "管理密钥、记录实验条件"]),
          ("执行面（E2B 沙箱）", C["purple"], C["lpurple"], ["固定镜像：OpenCode + 工具链",
                                                       "Python / LibreOffice / poppler 等", "依赖构建时冻结，运行时不下载",
                                                       "Agent 在独立工作区执行任务"]),
          ("模型面", C["orange"], C["lorange"], ["任意 OpenAI 兼容端点", "运行时切换 base_url + model",
                                                "换模型无需重建镜像", "内网模型：relay 中转 → 直连"])]
for i, (t, acc, lf, items) in enumerate(layers):
    x = 0.55 + i * 4.2
    card(s, x, 1.6, 3.85, 4.1, None, t, acc)
    for j, it in enumerate(items):
        chip(s, x + 0.25, 2.5 + j * 0.75, 3.35, 0.58, it, lf, C["ink"], size=13.5)
    if i < 2:
        arrow(s, x + 3.9, 3.65, x + 4.15, 3.65, C["gray"], 2)
chip(s, 0.55, 6.0, 12.25, 0.7, "OpenCode 关键配置：显式开启 tool_call（否则静默退化为纯聊天）· 关闭 LSP · 禁止运行时拉取模型列表 · "
     "禁用会卡住无人值守流程的提问工具", C["white"], C["ink"], size=12.5, line=C["line"])

# ---------------------------------------------------------------- 镜像模板 + E2B
s = new_slide("镜像模板 + E2B 沙箱：每题一个干净环境", "镜像上传腾讯云作为模板，每次评测都从同一模板启动沙箱",
              "02 评测环境")
flow_row(s, 0.6, 1.65, 0.9, ["构建镜像\nOpenCode + 工具链", "离线自检\n+ 冒烟测试", "推送腾讯云\n注册为 E2B 模板",
                             "按模板并发启动\n每模型 × 每题一个沙箱"],
         C["lblue"], C["blue"], total_w=12.2, size=14, gap=0.4)
adv = [("并发高", C["blue"], C["lblue"], "沙箱在云端弹性创建，多个模型、多道题同时运行，不受本机资源限制"),
       ("公平稳定", C["purple"], C["lpurple"], "所有模型使用同一镜像 digest；每题都是干净环境，互不污染，可复现"),
       ("易扩展", C["orange"], C["lorange"], "新评测环境只需构建新镜像模板，调度、评分、榜单链路全部复用")]
for i, (t, acc, lf, d) in enumerate(adv):
    x = 0.55 + i * 4.15
    box(s, x, 2.9, 3.95, 1.95, C["white"], line=C["line"], radius=0.05)
    chip(s, x + 0.25, 3.1, 1.5, 0.48, t, acc, C["white"], size=15, bold=True)
    text(s, x + 0.25, 3.7, 3.5, 1.1, d, size=13.5)
text(s, 0.6, 5.05, 6, 0.4, "多轮执行要点", size=15, bold=True, color=C["blue"])
pts = [("逐轮下发", "预置用户消息按轮发送，附件在对应轮次上传"),
       ("逐轮快照", "每轮结束保存工作区，区分输入附件与模型产物"),
       ("超时口径", "主榜只用首次 5 分钟结果，超时重跑单独统计"),
       ("可追溯", "断点续跑；记录镜像、模型、时限等实验条件")]
for i, (a, b) in enumerate(pts):
    x = 0.55 + (i % 2) * 6.15
    y = 5.5 + (i // 2) * 0.62
    chip(s, x, y, 1.3, 0.48, a, C["lblue"], C["blue"], size=12.5, bold=True)
    text(s, x + 1.4, y, 4.7, 0.48, b, size=13, anchor=MSO_ANCHOR.MIDDLE)

# ---------------------------------------------------------------- 多 harness
s = new_slide("扩展：多 Harness 镜像", "在同一基础镜像上扩展 5 种 Agent 框架，同一个模型可在不同框架下比较", "02 评测环境")
hs = [("OpenCode", "1.18.16"), ("Claude Code", "2.1.187"), ("Codex", "0.142.1"), ("OpenHands", "0.56.0"),
      ("DSH", "0.1.5rc1")]
for i, (n, v) in enumerate(hs):
    x = 0.55 + i * 2.48
    chip(s, x, 1.7, 2.3, 1.0, f"{n}\n版本 {v}", C["lblue"] if i else C["blue"], C["blue"] if i else C["white"],
         size=16, bold=True)
text(s, 0.55, 2.85, 12, 0.35, "通过 --harness 参数切换；版本写入镜像清单，以镜像 digest 作为版本号", size=13, color=C["gray"],
     align=PP_ALIGN.CENTER)
items = [("协议适配", "OpenAI / Anthropic 协议转换，同一个模型端点可接入不同框架"),
         ("统一条件", "统一上下文上限 128K、最大输出 32K"),
         ("统一轨迹", "各框架输出统一轨迹格式，同时保留原生会话日志"),
         ("已落地", "已为 MiniCPM 在其余 4 个 harness 上生成轨迹")]
for i, (a, b) in enumerate(items):
    y = 3.5 + i * 0.8
    chip(s, 1.2, y, 1.8, 0.58, a, C["lorange"], C["orange"], size=14, bold=True)
    text(s, 3.2, y, 9, 0.58, b, size=15, anchor=MSO_ANCHOR.MIDDLE)

# ---------------------------------------------------------------- Section 4: v1
s = new_slide("机评 v1：裁判模型直接读轨迹", "同题 A/B 对战，四选一：A 更好 / B 更好 / 都好 / 都不好", "03 机评")
card(s, 0.55, 1.6, 6.0, 5.2, None, "做法", C["blue"])
flow_row(s, 0.8, 2.45, 0.85, ["拼接材料\n每轮问题 + A/B 回复\n+ 文件名与大小", "裁判模型\n一次性判断"],
         C["lblue"], C["blue"], total_w=5.5, size=13, gap=0.4)
chip(s, 0.8, 3.5, 5.5, 0.55, "输出：整场四选一 + 理由", C["lorange"], C["orange"], size=14, bold=True)
bullets(s, 0.8, 4.3, 5.6, 2.4, ["A/B 位置平衡，同一模型对在同一道题上只计一次",
                                 "后续增加逐条 rubric 判断版本，要求给出证据",
                                 "冻结 78 组人评对局，换裁判、换模板重评对比"], size=13.5)
card(s, 6.8, 1.6, 6.0, 5.2, None, "问题：人机一致率不高", C["red"])
text(s, 7.05, 2.45, 5.6, 1.2, [[("54.73% → 62.02%", {"size": 34, "bold": True, "color": C["red"]})],
                               [("文本体感全量一致率，目标 85%", {"size": 13, "color": C["gray"]})]], size=14)
bullets(s, 7.05, 3.85, 5.6, 2.8, [
    ("分歧集中：", "“都不好”与“某一方更好”的边界"),
    ("看不到内容：", "只有文件名和大小，无法核实文件是否写对"),
    ("看不到上一轮：", "判断不了上一轮成果是否被破坏"),
    ("一次判整题：", "长轨迹信息多，容易遗漏"),
], size=13.5, accent=C["red"])

# ---------------------------------------------------------------- v2 Gandalf
s = new_slide("机评 v2：Agent 裁判逐轮查证", "让裁判像人评一样：先看题和标准 → 打开实际文件 → 比前后 → 逐项给出判断和证据", "03 机评")
steps = [("01", "提取本轮材料", "本轮问题 + rubric\nA/B 本轮回答", C["blue"]),
         ("02", "恢复前后工作区", "A/B 各自 本轮前 / 本轮后\n校验哈希，不可恢复标记出来", C["blue"]),
         ("03", "启动裁判 Agent", "OpenHands\nLLM + 终端 + 文件编辑器", C["purple"]),
         ("04", "主动检查", "读文件 → 比前后 → 核 rubric\n证据不足就继续查", C["orange"]),
         ("05", "逐项评判", "每条 rubric：是 / 否 / 无法判断\n附理由与证据；本轮四选一", C["orange"]),
         ("06", "汇总整场", "逐轮计分求和 → 整场四选一\n轮次结论冲突 → 人工复核", C["blue"])]
for i, (n, t, d, acc) in enumerate(steps):
    x = 0.55 + i * 2.1
    lf = C["lblue"] if acc == C["blue"] else (C["lpurple"] if acc == C["purple"] else C["lorange"])
    box(s, x, 1.75, 1.88, 3.1, C["white"], line=C["line"], radius=0.06)
    box(s, x, 1.75, 1.88, 0.07, acc, shape=MSO_SHAPE.RECTANGLE)
    chip(s, x + 0.15, 1.95, 0.5, 0.38, n, lf, acc, size=13, bold=True)
    text(s, x + 0.12, 2.45, 1.7, 0.5, t, size=15, bold=True)
    text(s, x + 0.12, 3.05, 1.7, 1.7, d, size=12, color=C["gray"])
    if i < 5:
        arrow(s, x + 1.9, 3.3, x + 2.08, 3.3, C["gray"], 1.5)
text(s, 0.55, 4.92, 12.25, 0.3, "↻ 每一轮重复 01–05，所有轮次完成后进入 06", size=12, color=C["purple"], align=PP_ALIGN.CENTER)
card(s, 0.55, 5.35, 6.0, 1.5, None, "关键设计", C["purple"])
text(s, 0.8, 6.0, 5.6, 0.8, ["每轮一个独立会话，只给本轮信息，不暴露原始轨迹目录",
                             "本轮前工作区只用于确认增删改与上一轮成果是否保留"], size=12.5)
card(s, 6.8, 5.35, 6.0, 1.5, None, "计分方式", C["orange"])
text(s, 7.05, 6.0, 5.6, 0.8, ["每轮：都好 (1,1) · A 好 (1,0) · B 好 (0,1) · 都不好 (0,0)",
                              "A、B 各自求和后比较，得到整场结论"], size=12.5)

# ---------------------------------------------------------------- v1 vs v2
s = new_slide("v1 与 v2 对比", "从“读文本下结论”到“查实物给证据”，更贴近人评的检查方式", "03 机评")
rows = [("", "v1 裁判模型", "v2 Agent 裁判"),
        ("文件信息", "只有文件名和大小", "打开文件、运行命令核对内容"),
        ("跨轮信息", "只看当轮", "比较本轮前/后，判断上一轮成果是否被破坏"),
        ("评分粒度", "整场一次给出结论", "逐轮、逐 rubric 评分，再汇总整场"),
        ("可追溯性", "一段理由", "每条结论附命令和路径证据"),
        ("异常处理", "—", "证据不足、轮次冲突 → 标记人工复核")]
tbl = s.shapes.add_table(len(rows), 3, Inches(0.9), Inches(1.7), Inches(11.5), Inches(4.6)).table
tbl.columns[0].width = Inches(2.2)
tbl.columns[1].width = Inches(4.1)
tbl.columns[2].width = Inches(5.2)
for r, row in enumerate(rows):
    for c_, val in enumerate(row):
        cell = tbl.cell(r, c_)
        cell.fill.solid()
        cell.fill.fore_color.rgb = (C["blue"] if c_ < 2 else C["purple"]) if r == 0 else \
            (C["lblue"] if c_ == 0 else (C["white"] if c_ == 1 else C["lpurple"]))
        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
        tf = cell.text_frame
        tf.paragraphs[0].text = ""
        run = tf.paragraphs[0].add_run()
        run.text = val
        _font(run, 15, C["white"] if r == 0 else C["ink"], r == 0 or c_ == 0)
        tf.paragraphs[0].alignment = PP_ALIGN.CENTER if c_ == 0 else PP_ALIGN.LEFT
text(s, 0.9, 6.45, 11.5, 0.4, "待验证：v2 在同一批人评对局上的人机一致率（重点看“都不好”与“某一方更好”的边界）", size=13,
     color=C["orange"])

# ---------------------------------------------------------------- Section 5: ranking method
s = new_slide("从对战到榜单：排名方法", "四选一结果 → Bradley-Terry 分数；人评与机评使用同一引擎、分开计算", "04 榜单")
flow_row(s, 0.6, 1.7, 0.95, ["对战结果\n胜 1 · 负 0 · 平 0.5", "数据校验\n去重 · 同裁判 · 同批次", "BT 拟合\n分数 + 95% 置信区间",
                             "出榜门槛\n场次 · 区间 · 稳定性", "榜单\n网页 / 表格 / JSON"],
         C["lblue"], C["blue"], total_w=12.2, size=13.5, gap=0.35)
card(s, 0.55, 3.0, 6.0, 3.8, None, "出榜门槛", C["blue"])
bullets(s, 0.8, 3.8, 5.6, 2.9, [("参战场次 ", "≥ 30"), ("分数区间宽度 ", "≤ 36"), ("最近三次相邻分数变化 ", "< 25"),
                                 ("裁判、rubric、prompt ", "已冻结"),
                                 ("对比图不连通、结果一边倒 ", "→ 阻止出榜")], size=14)
card(s, 6.8, 3.0, 6.0, 3.8, None, "同时展示两种胜率", C["orange"])
text(s, 7.05, 3.85, 5.6, 2.8, [[("含平局胜率", {"bold": True})], "(胜场数 + 平局数 × 0.5) / 全部场次",
                               [("分出胜负的胜率", {"bold": True})], "胜场数 / (胜场数 + 负场数)",
                               [("“都好”和“都不好”分开记录，计分时都按平局处理", {"color": C["gray"], "size": 12})]],
     size=14, space_after=6)

# ---------------------------------------------------------------- 机评榜单 + 新指标
s = new_slide("机评榜单与新增指标", "文本体感的空回答率、复读率等不适用 → 先统计错误类型，再定义 Agent 指标", "04 榜单")
mil = [("9.24", "网页榜单上线"), ("9.30", "扩到 7 个模型"), ("10.14", "MiniCPM 出榜"),
       ("10.16", "增量入榜流程"), ("10.22", "新增 2 个对比模型")]
for i, (d, t) in enumerate(mil):
    x = 0.55 + i * 2.48
    chip(s, x, 1.6, 0.72, 0.42, d, C["blue"], C["white"], size=12, bold=True)
    text(s, x + 0.78, 1.55, 1.7, 0.55, t, size=12, anchor=MSO_ANCHOR.MIDDLE)
metrics = [("运行稳定性", "四类终止错误率：执行超时 / 输入超长 / 文件收集超时 / 其他错误", "排名"),
           ("纠正落实率", "用户纠正后，模型是否真正改到位（45 个纠正轮）", "只计算"),
           ("命令错误恢复率", "命令出错后能否自己恢复，以及恢复需要的重试次数", "排名"),
           ("工具幻觉发生率", "调用了不存在的工具，且系统明确返回不存在", "只计算"),
           ("败因分析", "7 大类败因提及率 + 16 类细粒度败因，配代表性对局", "报告"),
           ("效率记录", "回复次数、工具调用次数、工具错误比例、逐轮耗时", "描述")]
for i, (a, b, tag) in enumerate(metrics):
    y = 2.3 + i * 0.7
    box(s, 0.55, y, 12.25, 0.6, C["white"], line=C["line"], radius=0.15)
    chip(s, 0.7, y + 0.08, 2.0, 0.44, a, C["lpurple"], C["purple"], size=13, bold=True)
    text(s, 2.85, y, 8.6, 0.6, b, size=13.5, anchor=MSO_ANCHOR.MIDDLE)
    chip(s, 11.6, y + 0.1, 1.05, 0.4, tag, C["lorange"] if tag == "只计算" else C["lblue"],
         C["orange"] if tag == "只计算" else C["blue"], size=11.5)
text(s, 0.55, 6.5, 12.3, 0.4, "“只计算”：纠正落实率、工具幻觉发生率的分母随模型跑到的轮次变化，模型之间不可比，因此不排名，只公开可判断样本数",
     size=12, color=C["gray"])

# ---------------------------------------------------------------- 人评榜单
s = new_slide("人评榜单", "人工逐轮标注 → 导入冻结对局 → 独立 BT 分池，用来校验机评", "04 榜单")
flow_row(s, 0.6, 1.75, 0.95, ["导出对局工单\n保持原 A/B 顺序", "可视化工具标注\n逐轮 rubric + 每轮结论", "确认整场结论\n只追加、可修订",
                             "导入并校验\n拒绝重复、错位标注", "人评暂定榜\n支持按任务维度查看"],
         C["lorange"], C["orange"], total_w=12.2, size=13.5, gap=0.35)
card(s, 0.55, 3.1, 6.0, 3.7, None, "为什么分池", C["orange"])
bullets(s, 0.8, 3.9, 5.6, 2.8, ["人评与机评不混在同一个池里计算",
                                 "分数只在同一模型池、同一批样本内有意义",
                                 "同一批对局可对比人评与机评结论，计算一致率"],
        size=14, accent=C["orange"])
card(s, 6.8, 3.1, 6.0, 3.7, None, "人评支撑机评改进", C["purple"])
bullets(s, 7.05, 3.9, 5.6, 2.8, ["冻结 78 组人评对局作为机评回归集",
                                  "换裁判模型、换模板在同一批对局上重评",
                                  "在同一页面对照人评与机评，定位分歧"],
        size=14, accent=C["purple"])

# ---------------------------------------------------------------- 可视化
s = new_slide("配套：轨迹可视化与标注工具", "一个页面完成审题、看轨迹、对比、标注、对照人机评")
feats = [("题目浏览", C["blue"], ["没有轨迹也能看题", "用户问题 + 附件 + 初始工作区", "用于审题、改题"]),
         ("双轨迹对比", C["purple"], ["同题两个模型按轮对齐", "回复 Markdown 并排展示", "工具调用输入 / 输出 / 错误"]),
         ("文件预览", C["orange"], ["DOCX / XLSX / PDF / 图片 / Markdown", "每轮文件修改前 / 后 diff", "标明新增 / 修改 / 删除"]),
         ("Rubric 标注", C["blue"], ["逐项 Yes / No / Unknown", "每轮结论 → 整场结论", "只追加不覆盖，保留修订历史"]),
         ("人机评对照", C["purple"], ["同页查看人评与机评结论", "查看历史 rubric 版本", "逐轮耗时展示"]),
         ("工单与榜单", C["orange"], ["导出 JSONL / ZIP 工单", "备注、按模型筛选", "榜单页直接跳转到对应轨迹"])]
for i, (t, acc, items) in enumerate(feats):
    x = 0.55 + (i % 3) * 4.15
    y = 1.6 + (i // 3) * 2.65
    card(s, x, y, 3.95, 2.45, None, t, acc)
    bullets(s, x + 0.2, y + 0.8, 3.6, 1.6, items, size=13, accent=acc, space_after=5)

# ---------------------------------------------------------------- 难点 & 下一步
s = new_slide("难点、不足与下一步")
card(s, 0.55, 1.3, 6.0, 5.5, None, "难点与解决", C["blue"])
dif = [("沙箱访问不到内网模型", "relay 中转 → 直连"), ("工具结果超时导致轨迹不完整", "整题重跑，主榜只用首次结果"),
       ("题目不可解 / 附件格式错误", "改题补附件、规范格式"), ("人机一致率停在 62%", "升级为 Agent 裁判逐轮查证"),
       ("两个“率”指标分母不一致", "只计算不排名，公开样本数")]
for i, (a, b) in enumerate(dif):
    y = 2.15 + i * 0.9
    text(s, 0.8, y, 5.6, 0.4, a, size=14, bold=True)
    text(s, 0.8, y + 0.38, 5.6, 0.4, [[("→ ", {"color": C["blue"], "bold": True}), (b, {})]], size=13, color=C["gray"])
card(s, 6.8, 1.3, 6.0, 5.5, None, "下一步", C["orange"])
nxt = [("机评可信度", "验证 Agent 裁判的一致率，攻克“都不好”与“某一方更好”的边界，目标 85%"),
       ("263 题新榜单", "修复跨轮可见性后整批重跑，确认 15B 模型的问题"),
       ("指标口径", "为两个“率”指标定义统一分母，恢复排名"),
       ("环境扩展", "离线搜索 / mock MCP 新镜像；多 harness 跨框架对比"),
       ("成本指标", "统一 token 记录口径后纳入榜单")]
for i, (a, b) in enumerate(nxt):
    y = 2.15 + i * 0.9
    chip(s, 7.05, y + 0.05, 1.6, 0.5, a, C["lorange"], C["orange"], size=12.5, bold=True)
    text(s, 8.8, y, 3.85, 0.85, b, size=12.5, anchor=MSO_ANCHOR.MIDDLE)

# ---------------------------------------------------------------- Thanks
s = prs.slides.add_slide(BLANK)
s.background.fill.solid()
s.background.fill.fore_color.rgb = C["bg"]
box(s, 0, 0, 0.25, 7.5, C["blue"], shape=MSO_SHAPE.RECTANGLE)
text(s, 1.0, 2.9, 11, 1.0, "谢谢！欢迎提问", size=40, bold=True)
text(s, 1.0, 3.9, 11, 0.6, "Agent 多轮体感评测体系 · 项目答辩", size=18, color=C["gray"])


# ---------------------------------------------------------------- Simple overview (placed after background)
s = new_slide("Agent 体感评测流程总览", "四个环节串成一条评测链路，后面逐一展开")
OVERVIEW_SLIDE = s
stages = [("01", "题目准备", C["blue"], C["lblue"], ["收集与清洗题目", "每题每轮生成 rubric"], "题目 + rubric"),
          ("02", "评测环境", C["blue"], C["lblue"], ["固定镜像 + E2B 沙箱", "多轮执行，生成轨迹"], "多轮轨迹 + 工作区"),
          ("03", "机评", C["purple"], C["lpurple"], ["同题 A/B 两两对战", "裁判 Agent 逐轮评判"], "对战结果"),
          ("04", "生成榜单", C["orange"], C["lorange"], ["机评榜单", "人评榜单"], "榜单 + 指标 + 报告")]
W, G, X0, Y0, H = 2.75, 0.42, 0.55, 2.0, 3.0
for i, (n, t, acc, lf, items, out_) in enumerate(stages):
    x = X0 + i * (W + G)
    box(s, x, Y0, W, H, C["white"], line=C["line"], radius=0.06)
    box(s, x, Y0, W, 0.08, acc, shape=MSO_SHAPE.RECTANGLE)
    chip(s, x + W / 2 - 0.35, Y0 + 0.3, 0.7, 0.45, n, lf, acc, size=16, bold=True)
    text(s, x, Y0 + 0.9, W, 0.55, t, size=22, bold=True, align=PP_ALIGN.CENTER)
    for j, it in enumerate(items):
        chip(s, x + 0.25, Y0 + 1.65 + j * 0.6, W - 0.5, 0.48, it, lf, C["ink"], size=13.5)
    if i < 3:
        arrow(s, x + W + 0.05, Y0 + H / 2, x + W + G - 0.05, Y0 + H / 2, C["gray"], 2.25)
    arrow(s, x + W / 2, Y0 + H + 0.05, x + W / 2, Y0 + H + 0.4, acc, 1.5)
    chip(s, x + 0.25, Y0 + H + 0.45, W - 0.5, 0.5, out_, acc, C["white"], size=13.5, bold=True)
text(s, 0.55, 6.1, 12.25, 0.4, "人评通过可视化工具逐轮标注，同时用来校验和改进机评", size=13, color=C["gray"],
     align=PP_ALIGN.CENTER)

# ---------------------------------------------------------------- reorder + renumber
lst = prs.slides._sldIdLst
ids = list(lst)
order = [prs.slides.index(sl) for sl in prs.slides]
def _move(slide, new_index):
    el = ids[prs.slides.index(slide)]
    lst.remove(el)
    lst.insert(new_index, el)
    ids[:] = list(lst)
# human leaderboard slide is the one titled "人评榜单"; detailed flow goes right after it
human = next(sl for sl in prs.slides if any(sh.has_text_frame and sh.text_frame.text == "人评榜单" for sh in sl.shapes))
_move(OVERVIEW_SLIDE, 2)
_move(DETAIL_SLIDE, prs.slides.index(human))  # removing detail first shifts human up by one
for i, sl in enumerate(prs.slides):
    for sh in sl.shapes:
        if sh.name == "page_no":
            sh.text_frame.paragraphs[0].runs[0].text = str(i + 1)

import sys
from pathlib import Path
# 默认写到 _generated 文件；目标已存在时拒绝覆盖（手工修改过的 PPT 不会被冲掉）。
# 用法：python build_defense_pptx.py [输出路径] [--force]
args = [a for a in sys.argv[1:] if a != "--force"]
out = Path(args[0] if args else "docs/ppt/Agent体感评测_答辩_generated.pptx")
if out.exists() and "--force" not in sys.argv:
    sys.exit(f"拒绝覆盖已存在的文件：{out}（换一个输出路径，或确认后加 --force）")
prs.save(out)
print("saved", out, len(prs.slides))
