"""Append 支线工作 slides to an EXISTING deck (never regenerates it).

Usage: python add_side_work_slides.py <input.pptx> <output.pptx>
Output must not exist. Slides are inserted before the final 致谢 slide; page numbers
(shapes named page_no) are renumbered.
"""
import sys
from pathlib import Path

from pptx import Presentation

src, dst = Path(sys.argv[1]), Path(sys.argv[2])
if dst.exists():
    sys.exit(f"拒绝覆盖已存在的文件：{dst}")

# Reuse style helpers from the build script (only the helper section, no slide building).
build = Path(__file__).with_name("build_defense_pptx.py").read_text(encoding="utf-8")
helpers = build.split("# ---------------------------------------------------------------- 1 Title")[0]
ns: dict = {}
exec(helpers, ns)
prs = Presentation(str(src))
ns["prs"] = prs
ns["BLANK"] = prs.slide_layouts[6]
g = ns
C, text, box, chip, card, bullets, arrow, hline = (g[k] for k in
                                                     ("C", "text", "box", "chip", "card", "bullets", "arrow", "hline"))
PP_ALIGN, MSO_ANCHOR, MSO_SHAPE, Inches = g["PP_ALIGN"], g["MSO_ANCHOR"], g["MSO_SHAPE"], g["Inches"]
new_slide = g["new_slide"]
SEC = "支线工作"
new = []

# ---------------------------------------------------------------- S1 文本体感人机一致率
s = new_slide("支线一：文本体感人机一致率提升", "目标：让机评偏好贴近人评偏好，一致率达到 85% 以上", SEC)
new.append(s)
card(s, 0.55, 1.55, 7.3, 2.55, None, "方法链条", C["purple"])
g["flow_row"](s, 0.75, 2.4, 0.75, ["人工偏好\n与理由", "逐题 rubric\nGPT-6-astra", "67 类题型\n粗粒度准则", "按准则重新\n生成 rubric",
                                    "机评 → 与\n人评比对"],
              C["lpurple"], C["purple"], total_w=6.9, size=12, gap=0.25)
text(s, 0.75, 3.3, 6.9, 0.7, ["数据：630 道文本题 + 3,128 条人工评估记录（问题、两个回答、偏好与理由）",
                              "切分：同一回答不同时出现在生成组与验证组，避免信息泄漏"], size=12, color=C["gray"])
card(s, 8.1, 1.55, 4.7, 2.55, None, "结果", C["red"])
text(s, 8.3, 2.3, 4.3, 1.7, [[("54.73% → 62.02%", {"size": 28, "bold": True, "color": C["red"]})],
                             [("全量 3,128 个回答对（DeepSeek-V4-Pro 裁判）", {"size": 12, "color": C["gray"]})],
                             [("快速验证集：58.21%（39/67）、61.63%（159/258）", {"size": 12, "color": C["gray"]})]],
     size=13)
card(s, 0.55, 4.35, 6.0, 2.45, None, "已否定的路线", C["orange"])
bullets(s, 0.75, 5.1, 5.6, 1.6, [("阈值路线：", "开发集上定的阈值无法外推到其他题"),
                                 ("调 judge prompt：", "有提升但幅度小"),
                                 ("rubric 加权重：", "决胜项 / 重要项 / 轻微项，无提升")],
        size=13, accent=C["orange"], space_after=6)
card(s, 6.8, 4.35, 6.0, 2.45, None, "结论与后续", C["blue"])
bullets(s, 7.0, 5.1, 5.6, 1.6, ["分歧集中在“都不好”与“某一方更好”的边界",
                                "应专攻四分类边界，而不是继续调 prompt",
                                "尝试 Agent as a judge 替代 LLM as judge（已用于主线机评 v2）"],
        size=13, space_after=6)

# ---------------------------------------------------------------- S2 chat 体感 benchmark 调研
s = new_slide("支线二：chat 体感 Benchmark 调研", "调研外部 benchmark 能否补充 chat 体感评测", SEC)
new.append(s)
bms = [("APTBench", "base model 经后训练成为 Agent 的潜力"),
       ("BullshitBench v2", "面对无意义或错误前提的问题，能否识别并指出"),
       ("EQ-Bench v3", "情绪理解与共情表达"),
       ("MultiChallenge", "多轮对话中的指令保持、上下文记忆与前后一致"),
       ("Creative Writing v3", "创意写作质量")]
text(s, 0.6, 1.55, 6, 0.4, "调研对象", size=16, bold=True, color=C["purple"])
for i, (n, d) in enumerate(bms):
    y = 2.05 + i * 0.66
    chip(s, 0.6, y, 2.4, 0.52, n, C["lpurple"], C["purple"], size=13.5, bold=True)
    text(s, 3.15, y, 3.4, 0.52, d, size=12.5, anchor=MSO_ANCHOR.MIDDLE)
card(s, 6.8, 1.55, 6.0, 2.3, None, "调研口径", C["blue"])
bullets(s, 7.05, 2.35, 5.6, 1.4, [("第一版：", "只看“测什么能力”"),
                                  ("补充后：", "同时看数据构造与评测流程，形成调研文档")], size=13.5)
card(s, 6.8, 4.05, 6.0, 2.75, None, "结论", C["orange"])
bullets(s, 7.05, 4.85, 5.6, 1.9, [("可用：", "验证指令遵循能力的 benchmark，可以作为 chat 体感的一部分"),
                                  ("不适用：", "面向复杂 Agent 轨迹的方法（检查探索是否合理、子目标是否完成、规划质量）不适用于当前的短对话数据")],
        size=13.5, accent=C["orange"], space_after=8)

# ---------------------------------------------------------------- S3 回归评测集 + rubric 复核
s = new_slide("支线三：文本体感回归评测集收集 / Rubric 复核", "为文本体感建立可重复使用的回归评测集（进行中）", SEC)
new.append(s)
steps = [("Rubric 复核", "复核文本题已生成的 rubric"),
         ("开放题筛选", "筛出开放题，单独处理"),
         ("收集与分类", "完成回归评测集的收集与分类"),
         ("调整分类 + 补题", "重新调整分类，从历史 badcase 中补题")]
g["flow_row"](s, 0.6, 1.75, 1.0, [f"{a}\n{b}" for a, b in steps], C["lorange"], C["orange"], total_w=12.2,
              size=14, gap=0.4)
card(s, 0.55, 3.2, 6.0, 3.6, None, "为什么要做", C["blue"])
bullets(s, 0.8, 4.0, 5.6, 2.7, ["模型迭代后需要一套固定题目做回归，快速发现体感退化",
                                 "rubric 质量直接影响机评结论，正式使用前需要人工复核",
                                 "历史 badcase 补进回归集，避免老问题重复出现"], size=13.5, space_after=8)
card(s, 6.8, 3.2, 6.0, 3.6, None, "当前状态", C["orange"])
bullets(s, 7.05, 4.0, 5.6, 2.7, [("已完成：", "rubric 复核、开放题筛选、回归集收集与分类"),
                                  ("进行中：", "调整分类，从历史 badcase 中补题"),
                                  ("待办：", "与榜单口径对齐")], size=13.5, accent=C["orange"], space_after=8)

# ---------------------------------------------------------------- move before the final 致谢 slide, renumber
lst = prs.slides._sldIdLst
ids = list(lst)
thanks_el = ids[len(ids) - len(new) - 1]
for el in ids[-len(new):]:
    lst.remove(el)
    lst.insert(list(lst).index(thanks_el), el)
for i, sl in enumerate(prs.slides):
    for sh in sl.shapes:
        if sh.name == "page_no":
            sh.text_frame.paragraphs[0].runs[0].text = str(i + 1)
prs.save(str(dst))
print("saved", dst, len(prs.slides))
