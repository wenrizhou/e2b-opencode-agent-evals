"""Replace 支线二 / 支线三 slides in an EXISTING deck (other slides untouched).

Usage: python replace_side_work_slides_v4.py <input.pptx> <output.pptx>
Finds slides whose title starts with "支线二" / "支线三", builds replacements at the same
positions, deletes the old ones, renumbers page_no. Output must not exist.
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
C, text, box, chip, card, bullets, arrow = (g[k] for k in ("C", "text", "box", "chip", "card", "bullets", "arrow"))
PP_ALIGN, MSO_ANCHOR = g["PP_ALIGN"], g["MSO_ANCHOR"]
new_slide, flow_row = g["new_slide"], g["flow_row"]
SEC = "支线工作"


def title_of(slide):
    for sh in slide.shapes:
        if sh.has_text_frame and sh.text_frame.text.strip():
            return sh.text_frame.text.strip()
    return ""


# ---------------------------------------------------------------- 支线二 chat 体感 Benchmark 调研
s2 = new_slide("支线二：chat 体感 Benchmark 调研",
               "寻找能补充 chat 体感（多轮记忆、指令遵循、纠错、情商、满意度）的外部 benchmark，并拆解其评测流程", SEC)
card(s2, 0.55, 1.55, 7.55, 5.3, None, "调研对象（按测的能力归类）", C["purple"])
groups = [
    ("用户体验\n满意度", [("UXBench", "真实对话 UX：判断满意度、易失败问题、抱怨后挽回", "GRM 打 好/差 概率"),
                       ("PersTurnBench", "按用户历史评分习惯预测新回复得分", "动态 rubric（Qwen3-8B）")]),
    ("多轮记忆\n与指令遵循", [("MultiChallenge", "利用早期信息、持续遵循约束、前后一致", "二元 rubric · pass@k"),
                         ("SysBench", "多轮中持续遵守 System Message 约束", "逐轮人工 checklist"),
                         ("Multi-IF", "三轮累积可验证指令，看是否遗忘", "程序化检查器"),
                         ("MT-Eval / MT-101", "回忆、扩展、逐步修改、追问（MT-Bench-101 同类）", "GPT-4 打 1–10 分")]),
    ("纠错与\n对话行为", [("FB-Bench", "接受正确纠错 / 坚持正确答案", "加权 checklist"),
                      ("NC-Bench", "当前状态下的下一步对话行为是否自然", "judge 分类 + 规则")]),
    ("情商与写作", [("EQ-Bench v3", "角色扮演中的共情、社交与洞察", "rubric + 成对比较"),
                ("Creative Writing v3", "单轮长文本创意写作", "rubric + 成对比较")]),
]
y = 2.3
for gname, rows in groups:
    h = 0.4 * len(rows)
    chip(s2, 0.75, y, 1.15, h - 0.06, gname, C["lpurple"], C["purple"], size=11.5, bold=True)
    for j, (n, what, how) in enumerate(rows):
        yy = y + j * 0.4
        text(s2, 2.0, yy, 1.85, 0.38, n, size=11.5, bold=True, color=C["purple"], anchor=MSO_ANCHOR.MIDDLE)
        text(s2, 3.85, yy, 2.55, 0.38, what, size=10, anchor=MSO_ANCHOR.MIDDLE, spacing=1.0, space_after=0)
        text(s2, 6.45, yy, 1.55, 0.38, how, size=10, color=C["gray"], anchor=MSO_ANCHOR.MIDDLE, spacing=1.0,
             space_after=0)
    y += h + 0.08

card(s2, 8.3, 1.55, 4.5, 2.5, None, "评分方式归纳", C["blue"])
bullets(s2, 8.5, 2.3, 4.15, 1.7, [
    ("逐条 rubric / checklist：", "MultiChallenge、SysBench、FB-Bench"),
    ("成对比较 + TrueSkill：", "EQ-Bench、Creative Writing，与 Arena 排名思路一致"),
    ("奖励模型 / 动态 rubric：", "UXBench、PersTurnBench"),
], size=11.5, space_after=5)
card(s2, 8.3, 4.25, 4.5, 2.6, None, "结论", C["orange"])
bullets(s2, 8.5, 5.0, 4.15, 1.8, [
    ("可直接接入：", "Multi-IF、Creative Writing v3 已支持，作为基础多轮/写作能力的底座"),
    ("方法一致：", "SysBench 的“逐轮人工约束 + judge”与我们的逐轮 rubric 做法相同"),
    ("可借鉴：", "PersTurnBench 用用户历史偏好生成动态 rubric"),
], size=11.5, accent=C["orange"], space_after=5)

# ---------------------------------------------------------------- 支线三 回归评测集收集 / Rubric 复核
s3 = new_slide("支线三：文本体感回归评测集收集 / Rubric 复核",
               "自动收集网上流传的大模型体感 badcase 题，按错误 pattern 归类，形成回归评测集", SEC)
card(s3, 0.55, 1.55, 12.25, 2.15, None, "收集工具：每天增量运行，只处理新内容", C["blue"])
flow_row(s3, 0.8, 2.4, 0.72, ["生成搜索词\n基础词·模型生成·新题扩展", "Google 搜索\n跳过见过的结果",
                              "抓取正文\n跳过已处理网址和转载", "LLM 抽题\n只收测模型的中英文题",
                              "题目去重\n重复只追加出处", "新题入库\n补答案·同步 Excel"],
         C["lblue"], C["blue"], total_w=11.75, size=12, gap=0.3)
text(s3, 0.8, 3.2, 11.75, 0.45, [[("网页去重 5 道关卡：", {"bold": True, "color": C["blue"]}),
                                  ("搜索词不重搜 · 标题+网站识别见过的结果 · 规范化网址 · 正文指纹识别转载 · GitHub 只读新增提交    ", {}),
                                  ("题目去重：", {"bold": True, "color": C["blue"]}),
                                  ("规范化完全相同 → 向量相似度 ≥0.96 → 0.80–0.96 交给 LLM 判断", {})]],
     size=11, color=C["gray"])

card(s3, 0.55, 3.9, 7.55, 2.95, None, "错误 pattern（一级分类，共 12 类 · 360 题）", C["purple"])
pats = [("日常常识应用", 68), ("数学计算与数量推理", 65), ("题意与条件理解", 59), ("逻辑与关系推理", 45),
        ("题目前提与条件检查", 24), ("语言与语义理解", 23), ("信息充分性判断", 21), ("字词与符号操作", 16),
        ("空间与顺序推理", 14), ("指令遵循与任务执行", 10), ("抗干扰能力", 8), ("时间与过程推理", 7)]
for i, (n, c) in enumerate(pats):
    col, row = i % 3, i // 3
    chip(s3, 0.75 + col * 2.43, 4.7 + row * 0.52, 2.33, 0.42, f"{n}  {c}", C["lpurple"], C["purple"], size=11)

card(s3, 8.3, 3.9, 4.5, 2.95, None, "Rubric 复核", C["orange"])
tb = text(s3, 8.5, 4.65, 4.1, 2.05, "", size=13)
tb.name = "rubric_review_text"

# ---------------------------------------------------------------- swap into place
lst = prs.slides._sldIdLst
ids = list(lst)
slides = list(prs.slides)
old2 = next(i for i, sl in enumerate(slides[:-2]) if title_of(sl).startswith("支线二"))
old3 = next(i for i, sl in enumerate(slides[:-2]) if title_of(sl).startswith("支线三"))
new2_el, new3_el = ids[-2], ids[-1]
for old_i, new_el in ((old2, new2_el), (old3, new3_el)):
    old_el = ids[old_i]
    lst.remove(new_el)
    lst.insert(list(lst).index(old_el), new_el)
    lst.remove(old_el)
    prs.part.drop_rel(old_el.rId)
for i, sl in enumerate(prs.slides):
    for sh in sl.shapes:
        if sh.name == "page_no":
            sh.text_frame.paragraphs[0].runs[0].text = str(i + 1)
prs.save(str(dst))
print("saved", dst, len(prs.slides), [title_of(sl)[:12] for sl in prs.slides][17:])
