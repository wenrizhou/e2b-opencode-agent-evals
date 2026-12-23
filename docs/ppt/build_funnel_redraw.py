"""Standalone redraw of the 线上回流清洗漏斗 figure (one slide, deck style).

Reuses helpers/C-dict from build_defense_pptx.py so style matches exactly.
Shapes are placed at the ORIGINAL slide-6 left-card coordinates
(card at 0.55/1.6/6.2/5.2, content x 0.8-6.4), so copying them into the
user's deck lands them in place.
Refuses to overwrite an existing output.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "线上回流清洗漏斗_重画.pptx")

if os.path.exists(OUT):
    sys.exit(f"REFUSED: {OUT} already exists; not overwriting.")

src = open(os.path.join(HERE, "build_defense_pptx.py"), encoding="utf-8").read()
prefix = src.split("# ---------------------------------------------------------------- 1 Title")[0]
exec(prefix)  # FONT, C, prs (13.333x7.5), BLANK, text/box/chip/arrow helpers

slide = prs.slides.add_slide(BLANK)
slide.background.fill.solid()
slide.background.fill.fore_color.rgb = C["bg"]

# ---- funnel figure (coords = left-card content zone of slide 6) ----
# r1 / r2: same style as old funnel rows (lpurple chip, purple bold text)
chip(slide, 0.80, 2.38, 5.60, 0.50, "原始请求   44,014",
     C["lpurple"], C["purple"], size=13, bold=True)
chip(slide, 1.00, 2.94, 5.20, 0.50, "去多模态   43,490（保留 98.8%）",
     C["lpurple"], C["purple"], size=13, bold=True)

# r3: structural problem note (amber, two lines; 2nd line auto size-2)
chip(slide, 0.85, 3.50, 5.50, 0.62,
     "发现结构问题：有单轮请求、多轮请求\n一次多轮会话被记录成多条前缀快照（[u1]、[u1,u2]…），与单轮混在一起",
     C["lorange"], C["orange"], size=12, bold=True)

# split label
text(slide, 0.80, 4.20, 5.60, 0.24, "单轮 / 多轮分开处理",
     size=11.5, color=C["gray"], bold=True, align=PP_ALIGN.CENTER)

# 单轮支 column (blue family, like the deck's right card accent)
chip(slide, 0.80, 4.52, 2.72, 0.38, "单轮支   26,472",
     C["lblue"], C["blue"], size=12, bold=True)
chip(slide, 0.80, 4.98, 2.72, 0.44, "精确去重 → 12,391",
     C["white"], C["ink"], size=11.5, line=C["line"])
chip(slide, 0.80, 5.50, 2.72, 0.44, "MinHash 近似去重 → 7,983",
     C["white"], C["ink"], size=11.5, line=C["line"])

# 多轮支 column (purple family)
chip(slide, 3.68, 4.52, 2.72, 0.38, "多轮支（含前缀快照）",
     C["lpurple"], C["purple"], size=12, bold=True)
chip(slide, 3.68, 4.98, 2.72, 0.36, "前缀去重（剔 7,565 快照）→ 9,451",
     C["white"], C["ink"], size=10.5, line=C["line"])
chip(slide, 3.68, 5.40, 2.72, 0.36, "精确去重 → 2,827",
     C["white"], C["ink"], size=11.5, line=C["line"])
chip(slide, 3.68, 5.82, 2.72, 0.36, "MinHash 近似去重 → 1,997",
     C["white"], C["ink"], size=11.5, line=C["line"])

# final stage (dark purple like old last row)
chip(slide, 0.90, 6.28, 5.40, 0.46, "质量过滤   单轮 7,599 · 多轮 1,838",
     C["purple"], C["white"], size=13, bold=True)

prs.save(OUT)
print("saved:", OUT)
