"""Replace the 支线一 slide in an EXISTING deck with two new slides (other slides untouched).

Usage: python replace_side1_slides_v5.py <input.pptx> <output.pptx>   (output must not exist)
"""
import sys
from pathlib import Path

from pptx import Presentation

src, dst = Path(sys.argv[1]), Path(sys.argv[2])
if dst.exists():
    sys.exit(f"拒绝覆盖已存在的文件：{dst}")

build = Path(__file__).with_name("build_defense_pptx.py").read_text(encoding="utf-8")
ns: dict = {}
exec(build.split("# ---------------------------------------------------------------- 1 Title")[0], ns)
prs = Presentation(str(src))
ns["prs"] = prs
ns["BLANK"] = prs.slide_layouts[6]
g = ns
C, text, box, chip, card, bullets = (g[k] for k in ("C", "text", "box", "chip", "card", "bullets"))
PP_ALIGN, MSO_ANCHOR = g["PP_ALIGN"], g["MSO_ANCHOR"]
new_slide, flow_row = g["new_slide"], g["flow_row"]
SEC = "支线工作"


def title_of(slide):
    for sh in slide.shapes:
        if sh.has_text_frame and sh.text_frame.text.strip():
            return sh.text_frame.text.strip()
    return ""


# ---------------------------------------------------------------- 支线一（上）
s1 = new_slide("支线一：文本体感人机一致率提升（上）",
               "机评四分类（A好 / B好 / 都好 / 都不好）与人工标签完全一致的比例；分母为回答对数", SEC)
chip(s1, 0.55, 1.5, 12.25, 0.42, "数据口径：原始题库 630 题，614 题有人工标签，约 3,128 个回答对",
     C["lblue"], C["blue"], size=12.5)
card(s1, 0.55, 2.1, 7.6, 4.75, None, "实验时间轴（全量）", C["purple"])
hdr = [("时间", 0.8, 0.8), ("方案", 1.65, 3.4), ("Judge", 5.1, 1.7), ("一致率", 6.85, 1.15)]
for t, x, w in hdr:
    text(s1, x, 2.85, w, 0.35, t, size=11.5, bold=True, color=C["gray"])
rows = [("09/07", "初始机评：原始 rubric + 原题 judge prompt", "DeepSeek-v4-flash", "53.95%", False),
        ("09/15", "原始 rubric + 直接四分类", "DeepSeek-v4-pro", "54.73%", False),
        ("09/11", "生成版 rubric + 直接四分类", "DeepSeek-v4-pro", "62.02%", True),
        ("10/19", "生成版 rubric，换 Judge", "Gemini-3.8-Flash", "64.06%", False),
        ("10/19", "先判 A、B 是否合格，再映射四分类（v3）", "Gemini-3.8-Flash", "64.89%", True)]
for i, (d, plan, j, r, hi) in enumerate(rows):
    yy = 3.25 + i * 0.7
    box(s1, 0.75, yy, 7.2, 0.6, C["lpurple"] if hi else C["white"], line=C["line"], radius=0.15)
    text(s1, 0.8, yy, 0.8, 0.6, d, size=12, color=C["gray"], anchor=MSO_ANCHOR.MIDDLE)
    text(s1, 1.65, yy, 3.4, 0.6, plan, size=12, anchor=MSO_ANCHOR.MIDDLE, spacing=1.0, space_after=0)
    text(s1, 5.1, yy, 1.7, 0.6, j, size=11, color=C["gray"], anchor=MSO_ANCHOR.MIDDLE)
    text(s1, 6.85, yy, 1.05, 0.6, r, size=15 if hi else 13, bold=True,
         color=C["red"] if hi else C["ink"], anchor=MSO_ANCHOR.MIDDLE)

card(s1, 8.4, 2.1, 4.4, 2.0, None, "方法链条", C["blue"])
flow_row(s1, 8.6, 2.95, 0.9, ["人工偏好\n与理由", "归纳 67\n类原则", "逐题重新生成\nrubric", "机评与\n人评比对"],
         C["lblue"], C["blue"], total_w=4.0, size=11, gap=0.18)
card(s1, 8.4, 4.3, 4.4, 2.55, None, "关键结论", C["red"])
bullets(s1, 8.6, 5.05, 4.05, 1.75, [
    ("重新生成 rubric 有效：", "同一批样本上 DeepSeek 作 Judge +7.29pp，Gemini +2.27pp"),
    ("但原因未定：", "可能是 rubric 条数变多，而非理解更好"),
    ("改 prompt 收益小：", "v1 / v2 / v3 在 63.45%–64.89%"),
], size=11.5, accent=C["red"], space_after=5)

# ---------------------------------------------------------------- 支线一（下）
s2 = new_slide("支线一：文本体感人机一致率提升（下）", "试过但没有提升的路线，以及后续方向", SEC)
routes = [
    ("阈值法", "逐条 rubric 打分 → 归一化 → 搜索分差 D 与质量阈值 Q",
     [("开发集拟合", "67.16%", C["gray"]), ("冻结阈值后验证", "≈51%", C["red"])],
     "开发集上定的阈值无法外推到新题（133 对验证集）"),
    ("偏好敏感 rubric", "rubric 分为决胜项 / 重要项 / 轻微项，配合角色化 Judge",
     [("原生成版 rubric", "65.12%", C["gray"]), ("偏好敏感版", "61.63%", C["red"])],
     "同一批 258 对上，分级后反而更低"),
    ("重要项否决", "任一重要项不满足即判该回答“不好”",
     [("原方案", "64.11%", C["gray"]), ("重要项否决", "63.03%", C["red"])],
     "人工都不好而 Judge 选一方：617 → 296；人工选一方而 Judge 判都不好：143 → 540"),
]
for i, (name, how, nums, note) in enumerate(routes):
    x = 0.55 + i * 4.15
    card(s2, x, 1.55, 3.95, 3.6, None, name, C["orange"])
    text(s2, x + 0.2, 2.3, 3.55, 0.65, how, size=12, color=C["gray"])
    for k, (lab, val, col) in enumerate(nums):
        xx = x + 0.2 + k * 1.8
        text(s2, xx, 3.0, 1.75, 0.3, lab, size=11, color=C["gray"], align=PP_ALIGN.CENTER)
        text(s2, xx, 3.3, 1.75, 0.5, val, size=22, bold=True, color=col, align=PP_ALIGN.CENTER)
    text(s2, x + 2.0 - 0.15, 3.38, 0.3, 0.4, "→", size=18, color=C["gray"], align=PP_ALIGN.CENTER)
    text(s2, x + 0.2, 4.0, 3.55, 1.05, note, size=11.5)

card(s2, 0.55, 5.35, 12.25, 1.5, None, "问题与后续", C["blue"])
bullets(s2, 0.75, 6.05, 11.9, 0.8, [
    "分歧集中在“都不好”与“某一方更好”的边界上，继续调 prompt 很难突破；重要项否决只是把错误从一个方向挪到另一个方向",
    "后续改用 Agent 作 Judge，可自由查看材料再判断，已用于主线机评 v2",
], size=12.5, space_after=4)

# ---------------------------------------------------------------- swap into place
lst = prs.slides._sldIdLst
ids = list(lst)
slides = list(prs.slides)
old = next(i for i, sl in enumerate(slides[:-2]) if title_of(sl).startswith("支线一"))
old_el = ids[old]
for el in (ids[-2], ids[-1]):
    lst.remove(el)
    lst.insert(list(lst).index(old_el), el)
lst.remove(old_el)
prs.part.drop_rel(old_el.rId)
for i, sl in enumerate(prs.slides):
    for sh in sl.shapes:
        if sh.name == "page_no":
            sh.text_frame.paragraphs[0].runs[0].text = str(i + 1)
prs.save(str(dst))
print("saved", dst, len(prs.slides), [title_of(sl)[:14] for sl in prs.slides][17:])
