"""Build a STANDALONE 2-slide deck for 工作价值新增页, in the same style as the defense deck.

Page 1: 发现公司自研模型的问题 (MiniCPM5-15B-A2.5B bad case 归因)
Page 2: 让 Agent 评测体系更可信 + 发现数据集本身的问题 (writing-bench / arena-hard)

Does NOT open or modify any existing deck. Refuses to overwrite an existing output.
Usage: python build_value_slides.py [output.pptx]
"""
import sys
from pathlib import Path

here = Path(__file__).parent
dst = Path(sys.argv[1]) if len(sys.argv) > 1 else here / "工作价值新增页.pptx"
if dst.exists():
    sys.exit(f"拒绝覆盖已存在的文件：{dst}")

build = (here / "build_defense_pptx.py").read_text(encoding="utf-8")
g: dict = {}
exec(build.split("# ---------------------------------------------------------------- 1 Title")[0], g)
prs = g["prs"]
C, text, box, chip, card, bullets = (g[k] for k in ("C", "text", "box", "chip", "card", "bullets"))
PP_ALIGN, MSO_ANCHOR = g["PP_ALIGN"], g["MSO_ANCHOR"]
new_slide, flow_row = g["new_slide"], g["flow_row"]
SEC = "工作价值"

# ---------------------------------------------------------------- 页 1：发现公司自研模型的问题
s1 = new_slide("工作价值：发现公司自研模型的问题",
               "MiniCPM5-15B-A2.5B · 从 Agent 体感 / 文本体感的 bad case 定位到模型侧确切缺陷", SEC)

card(s1, 0.55, 1.5, 3.85, 3.15, "01", "工具调用缺 ID 字段", C["blue"], title_size=15)
bullets(s1, 0.73, 2.30, 3.52, 2.25, [
    ("现象：", "回复里出现 <function>…</function> 普通文本，工具调用失败"),
    ("根因：", "结构化工具调用没给 ID 字段，OpenCode 解析不出来"),
    ("定位：", "偶发；同题前序轮 / 前序工具调用都成功 → 排除环境，锁定模型"),
], size=10.5, accent=C["blue"], space_after=5)

card(s1, 4.75, 1.5, 3.85, 3.15, "02", "路径幻觉：拼出不存在路径", C["purple"], title_size=15)
bullets(s1, 4.93, 2.30, 3.52, 2.25, [
    ("现象：", "题面只说「看学习资料 / 考试公告」，模型直接拼出 /workspace/tasks/…/国家公务员考试公告.txt 去查"),
    ("自纠：", "下一轮重扫工作区拿到正确路径，但首轮已出错"),
], size=10.5, accent=C["purple"], space_after=5)

card(s1, 8.95, 1.5, 3.85, 3.15, "03", "无合适工具时直接拒答", C["orange"], title_size=15)
bullets(s1, 9.13, 2.30, 3.52, 2.25, [
    ("现象：", "2B 模型没有可用工具时，不回退到模型自身知识作答，而是直接拒答"),
    ("影响：", "任务中断，用户拿到的是「做不了」而不是「尽力做」"),
], size=10.5, accent=C["orange"], space_after=5)

card(s1, 0.55, 4.85, 12.25, 2.0, None, "文本体感：错误 pattern 划分 → 模型画像", C["green"], title_size=15)
text(s1, 0.75, 5.55, 11.85, 0.35,
     "对各类错误有比较好的 pattern 划分；通过 bad case 分析，把「体感差」翻译成可执行的模型行为结论：",
     size=11.5, color=C["ink"])
chip(s1, 0.75, 6.05, 2.35, 0.5, "拒答尺度偏紧", C["lgreen"], C["green"], size=13, bold=True)
chip(s1, 3.25, 6.05, 2.35, 0.5, "创作体感偏弱", C["lgreen"], C["green"], size=13, bold=True)
text(s1, 5.85, 6.05, 6.7, 0.5,
     "→ 直接作为模型 / 训练侧的改进输入；也证明这套评测能稳定产出此类结论",
     size=10.5, color=C["gray"], anchor=MSO_ANCHOR.MIDDLE)

# ---------------------------------------------------------------- 页 2：评测体系更可信 + 数据集问题
s2 = new_slide("工作价值：让评测体系更可信，并发现数据集本身的问题",
               "评测置信度建设 · 重审 writing-bench / arena-hard 并给出改进方案", SEC)

card(s2, 0.55, 1.5, 6.0, 5.35, None, "让 Agent 评测体系更置信", C["purple"])
bullets(s2, 0.75, 2.28, 5.6, 3.5, [
    ("题目侧 · 清洗纠正：", "不可解题改写 / 补附件，删除「再强的模型也做不了」的题"),
    ("生成侧 · 控制变量：", "镜像 / harness / 提示词 / 模拟用户全部冻结，轨迹生成只替换模型"),
    ("机评侧 · 缺陷诊断：", "从人机一致率 + judge 理由，定位旧机评「只读文本下结论」的问题"),
    ("机评侧 · 方式改正：", "v2 改用 Agent 作 Judge——查实物、给证据，更贴近人评"),
    ("榜单侧 · 指标扩展：", "把运行错误、运行耗时等体感指标做进榜单，不再只排「正常轨迹」"),
], size=11.5, accent=C["purple"], space_after=8)
flow_row(s2, 0.75, 5.95, 0.45, ["题目清洗", "轨迹生成", "机评", "榜单"],
         C["lpurple"], C["purple"], size=11.5, total_w=5.6)
text(s2, 0.75, 6.5, 5.6, 0.3, "全链路每个环节都可复核：谁改了什么、为什么改", size=10.5, color=C["gray"])

card(s2, 6.80, 1.5, 6.0, 5.35, None, "发现数据集本身的问题", C["orange"])
text(s2, 7.0, 2.22, 5.6, 0.35,
     "契机：替换 arena-hard / writing-bench 的 judge model 时，重新审了这两个 benchmark",
     size=10.5, color=C["gray"])
chip(s2, 7.0, 2.60, 2.1, 0.38, "writing-bench（1k 题）", C["lorange"], C["orange"], size=11, bold=True)
bullets(s2, 7.0, 3.06, 5.6, 1.45, [
    ("落后：", "rubric 只看「做到」、不看「做好」"),
    ("失真：", "小模型忠于 rubric 分数稳定；强模型（GLM / DS 等）考虑 rubric 外的情况 → 反而打更低"),
    ("解释：", "我们 writing-bench 分数接近 Qwen3.6，内部体感却差一截"),
], size=10.5, accent=C["orange"], space_after=4)
bullets(s2, 7.0, 4.66, 5.6, 0.35, [
    ("方案：", "用新 rubric 生成 pipeline 重写 1k 题 rubric → 恢复区分度"),
], size=10.5, accent=C["green"], space_after=0)
chip(s2, 7.0, 5.08, 2.1, 0.38, "arena-hard", C["lorange"], C["orange"], size=11, bold=True)
bullets(s2, 7.0, 5.54, 5.6, 0.8, [
    ("失真：", "baseline 回复老旧；被测模型已强不少，标签却只有 A>B / A>>B，顶部无区分度"),
], size=10.5, accent=C["orange"], space_after=4)
bullets(s2, 7.0, 6.30, 5.6, 0.35, [
    ("方案：", "baseline 换人工 gold answer / 强模型回复 + 人工审改"),
], size=10.5, accent=C["green"], space_after=0)

# ---------------------------------------------------------------- 收尾：页码留空（用户自行编号）
for sl in prs.slides:
    for sh in sl.shapes:
        if sh.name == "page_no":
            sh.text_frame.paragraphs[0].runs[0].text = ""
prs.save(str(dst))
print("saved", dst, len(prs.slides))
